from __future__ import annotations

import logging
import os
import string
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from fastapi import HTTPException, status

from app.config import get_settings

logger = logging.getLogger(__name__)

IGNORED_DIRS = {"$RECYCLE.BIN", "System Volume Information", ".Trashes", ".Spotlight-V100"}


@dataclass
class UsbDriveInfo:
    drive_id: str
    label: str
    mount_path: str
    free_bytes: Optional[int] = None


@dataclass
class UsbFileEntry:
    name: str
    relative_path: str
    is_dir: bool
    size_bytes: int
    extension: str
    modified_ts: float


def list_removable_drives() -> List[UsbDriveInfo]:
    """
    Detect ONLY removable USB drives (never C:\\, desktop, or internal system disks).
    When KIOSK_USB_TEST_ROOT is explicitly configured for automated tests, exposes that
    isolated directory as a virtual removable drive.
    """
    settings = get_settings()
    if settings.usb_test_root.strip():
        root = Path(settings.usb_test_root.strip()).resolve()
        if root.exists() and root.is_dir():
            return [UsbDriveInfo(drive_id="USB_TEST", label="Test USB Drive", mount_path=str(root))]
        return []

    drives: List[UsbDriveInfo] = []
    if sys.platform == "win32":
        try:
            import win32api
            import win32file

            bitmask = win32api.GetLogicalDrives()
            for idx, letter in enumerate(string.ascii_uppercase):
                if not (bitmask & (1 << idx)):
                    continue
                root_path = f"{letter}:\\"
                try:
                    dtype = win32file.GetDriveType(root_path)
                    if dtype == win32file.DRIVE_REMOVABLE:
                        try:
                            vol_info = win32api.GetVolumeInformation(root_path)
                            vol_label = vol_info[0] or f"USB Drive ({letter}:)"
                        except Exception:
                            vol_label = f"USB Drive ({letter}:)"
                        try:
                            _, total_free, _ = win32api.GetDiskFreeSpaceEx(root_path)
                        except Exception:
                            total_free = None
                        drives.append(
                            UsbDriveInfo(
                                drive_id=letter,
                                label=vol_label,
                                mount_path=root_path,
                                free_bytes=total_free,
                            )
                        )
                except Exception:
                    continue
        except Exception as exc:
            logger.warning("Windows USB drive enumeration failed: %s", exc)
        return drives

    # Linux/macOS removable media mount points
    for base in (Path("/media"), Path("/mnt"), Path("/Volumes")):
        if not base.exists():
            continue
        for child in base.iterdir():
            if child.is_dir() and not child.name.startswith("."):
                # Avoid /media/user container level on Ubuntu by descending 1 level if needed
                if base == Path("/media") and any(sub.is_dir() for sub in child.iterdir()):
                    for sub in child.iterdir():
                        if sub.is_dir():
                            drives.append(UsbDriveInfo(drive_id=sub.name, label=sub.name, mount_path=str(sub)))
                else:
                    drives.append(UsbDriveInfo(drive_id=child.name, label=child.name, mount_path=str(child)))
    return drives


def resolve_usb_path(drive_id: str, relative_path: str = "") -> tuple[UsbDriveInfo, Path]:
    """Resolve and strictly confine a path inside an active removable USB drive."""
    drives = {d.drive_id: d for d in list_removable_drives()}
    drive = drives.get(drive_id)
    if not drive:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="USB drive not found or disconnected. Please reinsert your USB drive.",
        )

    base = Path(drive.mount_path).resolve()
    rel = relative_path.strip().lstrip("/\\")
    target = (base / rel).resolve() if rel else base

    try:
        if not target.is_relative_to(base):
            raise ValueError("Path escapes USB root")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access outside removable USB storage is strictly blocked.",
        ) from exc

    if not target.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Selected USB folder or file not found.")

    return drive, target


def browse_usb_directory(
    drive_id: str,
    relative_path: str,
    allowed_extensions: List[str],
) -> tuple[UsbDriveInfo, str, List[UsbFileEntry]]:
    drive, target_dir = resolve_usb_path(drive_id, relative_path)
    if not target_dir.is_dir():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Target path is not a folder.")

    base = Path(drive.mount_path).resolve()
    allowed = {e.lower().lstrip(".") for e in allowed_extensions}
    entries: List[UsbFileEntry] = []

    try:
        children = sorted(target_dir.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cannot read USB directory.") from exc

    for child in children:
        name = child.name
        if name.startswith(".") or name in IGNORED_DIRS:
            continue
        try:
            rel_str = child.resolve().relative_to(base).as_posix()
            st = child.stat()
        except Exception:
            continue

        if child.is_dir():
            entries.append(
                UsbFileEntry(
                    name=name,
                    relative_path=rel_str,
                    is_dir=True,
                    size_bytes=0,
                    extension="",
                    modified_ts=st.st_mtime,
                )
            )
        elif child.is_file():
            ext = child.suffix.lower().lstrip(".")
            if ext in allowed:
                entries.append(
                    UsbFileEntry(
                        name=name,
                        relative_path=rel_str,
                        is_dir=False,
                        size_bytes=st.st_size,
                        extension=ext,
                        modified_ts=st.st_mtime,
                    )
                )

    cur_rel = "" if target_dir == base else target_dir.relative_to(base).as_posix()
    return drive, cur_rel, entries


def eject_usb_drive(drive_id: str) -> tuple[bool, str]:
    """Attempt safe hardware/volume dismount for a removable USB drive on Windows."""
    drive, _ = resolve_usb_path(drive_id, "")
    if get_settings().usb_test_root.strip():
        return True, "Test USB drive marked safe to remove."

    if sys.platform != "win32":
        return True, f"You may safely unplug USB drive '{drive.label}'."

    try:
        import ctypes
        from ctypes import wintypes

        GENERIC_READ = 0x80000000
        GENERIC_WRITE = 0x40000000
        FILE_SHARE_READ = 0x00000001
        FILE_SHARE_WRITE = 0x00000002
        OPEN_EXISTING = 3
        FSCTL_LOCK_VOLUME = 0x00090018
        FSCTL_DISMOUNT_VOLUME = 0x00090020
        IOCTL_STORAGE_EJECT_MEDIA = 0x002D4808

        kernel32 = ctypes.windll.kernel32
        vol_path = f"\\\\.\\{drive.drive_id}:"
        handle = kernel32.CreateFileW(
            vol_path,
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if handle == -1 or handle == wintypes.HANDLE(-1).value:
            return False, f"Windows is still accessing {drive.drive_id}:. Close open previews or try again in a few seconds."

        bytes_returned = wintypes.DWORD(0)
        try:
            kernel32.DeviceIoControl(handle, FSCTL_LOCK_VOLUME, None, 0, None, 0, ctypes.byref(bytes_returned), None)
            kernel32.DeviceIoControl(handle, FSCTL_DISMOUNT_VOLUME, None, 0, None, 0, ctypes.byref(bytes_returned), None)
            ok = kernel32.DeviceIoControl(
                handle, IOCTL_STORAGE_EJECT_MEDIA, None, 0, None, 0, ctypes.byref(bytes_returned), None
            )
            if ok:
                return True, f"USB drive ({drive.drive_id}:) safely ejected. You may unplug it now."
            return False, f"Volume dismounted, but Windows could not physically eject {drive.drive_id}:."
        finally:
            kernel32.CloseHandle(handle)
    except Exception as exc:
        logger.warning("USB eject failed for %s: %s", drive_id, exc)
        return False, "Could not auto-eject USB drive; wait until activity finishes before unplugging."
