from __future__ import annotations

import secrets
import shutil
from pathlib import Path
from typing import List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import SystemSettings
from app.routers.documents import process_staged_files_into_job
from app.schemas import (
    PrintJobResponse,
    UsbBrowseResponse,
    UsbDriveResponse,
    UsbEjectRequest,
    UsbFileEntryResponse,
    UsbImportRequest,
)
from app.services.audit_service import record_audit
from app.services.converter_service import (
    DocumentValidationError,
    sanitize_filename,
    validate_file_extension,
)
from app.services.session_service import require_kiosk_session, session_manager
from app.services.usb_service import (
    browse_usb_directory,
    eject_usb_drive,
    list_removable_drives,
    resolve_usb_path,
)

router = APIRouter(prefix="/api/usb", tags=["usb"])


@router.get("/drives", response_model=List[UsbDriveResponse])
def get_usb_drives(
    session_id: str = Depends(require_kiosk_session),
):
    drives = list_removable_drives()
    return [
        UsbDriveResponse(
            drive_id=d.drive_id,
            label=d.label,
            mount_path=d.mount_path,
            free_bytes=d.free_bytes,
        )
        for d in drives
    ]


@router.get("/browse", response_model=UsbBrowseResponse)
def browse_usb(
    drive_id: str = Query(..., min_length=1),
    path: str = Query(default=""),
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    sys_cfg = db.query(SystemSettings).first()
    allowed = sys_cfg.allowed_extensions if sys_cfg else ["pdf", "jpg", "jpeg", "png", "docx", "pptx"]
    drive, cur_rel, entries = browse_usb_directory(drive_id, path, allowed)
    return UsbBrowseResponse(
        drive=UsbDriveResponse(
            drive_id=drive.drive_id,
            label=drive.label,
            mount_path=drive.mount_path,
            free_bytes=drive.free_bytes,
        ),
        current_path=cur_rel,
        entries=[
            UsbFileEntryResponse(
                name=e.name,
                relative_path=e.relative_path,
                is_dir=e.is_dir,
                size_bytes=e.size_bytes,
                extension=e.extension,
                modified_ts=e.modified_ts,
            )
            for e in entries
        ],
    )


@router.post("/import", response_model=PrintJobResponse)
async def import_from_usb(
    payload: UsbImportRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    """
    Safely copy customer-selected files from removable USB storage into the
    isolated session temp folder (read-only on USB; never modifies/deletes USB originals).
    """
    sys_cfg = db.query(SystemSettings).first()
    if sys_cfg and sys_cfg.maintenance_mode:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Kiosk is currently in maintenance mode.",
        )

    allowed_exts = sys_cfg.allowed_extensions if sys_cfg else ["pdf", "jpg", "jpeg", "png", "docx", "pptx"]
    max_mb = sys_cfg.max_upload_size_mb if sys_cfg else 25
    max_bytes = max_mb * 1024 * 1024

    session_dir = session_manager.touch_session(session_id, sys_cfg.session_timeout_seconds if sys_cfg else 180, db=db)
    staging_dir = session_dir / "original" / f"usb_{secrets.token_hex(6)}"
    staging_dir.mkdir(parents=True, exist_ok=True)

    staged_entries: List[Tuple[Path, str, str, int, str, Optional[str]]] = []
    total_bytes = 0
    pw_map = payload.passwords_map or {}

    for idx, rel_path in enumerate(payload.file_paths):
        _, usb_file = resolve_usb_path(payload.drive_id, rel_path)
        if not usb_file.is_file():
            raise HTTPException(status_code=400, detail=f"'{rel_path}' is not a readable file.")

        safe_name = sanitize_filename(usb_file.name)
        try:
            ext = validate_file_extension(safe_name, allowed_exts)
        except DocumentValidationError as exc:
            raise HTTPException(status_code=400, detail={"code": exc.code, "message": exc.user_message})

        file_len = usb_file.stat().st_size
        if file_len == 0:
            raise HTTPException(status_code=400, detail={"code": "EMPTY_FILE", "message": f"'{safe_name}' is empty."})
        total_bytes += file_len
        if total_bytes > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail={"code": "FILE_TOO_LARGE", "message": f"Selected files exceed the {max_mb} MB limit."},
            )

        dst_path = staging_dir / f"{idx + 1}_{safe_name}"
        shutil.copy2(usb_file, dst_path)
        file_pw = pw_map.get(rel_path) or pw_map.get(safe_name) or payload.password
        staged_entries.append((dst_path, ext, safe_name, file_len, "application/octet-stream", file_pw))

    record_audit(
        db,
        actor_type="kiosk",
        actor_id=session_id,
        action="usb_files_imported",
        details={"drive_id": payload.drive_id, "count": len(staged_entries)},
    )
    db.commit()

    return await process_staged_files_into_job(db=db, session_id=session_id, staged_entries=staged_entries)


@router.post("/eject")
def safe_eject_usb(
    payload: UsbEjectRequest,
    session_id: str = Depends(require_kiosk_session),
    db: Session = Depends(get_db),
):
    ok, msg = eject_usb_drive(payload.drive_id)
    record_audit(
        db,
        actor_type="kiosk",
        actor_id=session_id,
        action="usb_eject_requested",
        details={"drive_id": payload.drive_id, "ejected": ok},
    )
    db.commit()
    return {"ejected": ok, "message": msg}
