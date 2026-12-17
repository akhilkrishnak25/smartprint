from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Literal, Optional

import cv2
import numpy as np
import psutil

from app.services.cv_pipeline.image_enhancement import EnhancementOptions, enhance_document_image

logger = logging.getLogger(__name__)

DocResTask = Literal[
    "deshadowing",
    "dewarping",
    "deblurring",
    "appearance",
    "binarization",
    "end2end",
]

DOCRES_SUPPORTED_TASKS: List[str] = [
    "deshadowing",
    "dewarping",
    "deblurring",
    "appearance",
    "binarization",
    "end2end",
]

BACKEND_ROOT = Path(__file__).resolve().parent.parent.parent.parent


@dataclass
class DocResCapabilities:
    available: bool
    torch_available: bool
    device: str  # "cuda" | "cpu" | "none"
    repo_present: bool
    docres_weights_present: bool
    mbd_weights_present: bool
    sufficient_memory: bool
    available_ram_gb: float
    repo_dir: str
    weights_dir: str
    supported_tasks: List[str]
    fallback_mode: str
    reason: Optional[str] = None


@dataclass
class DocResRunResult:
    image: np.ndarray
    task: DocResTask
    executed_engine: str  # "docres" | "opencv_fallback"
    fallback_used: bool
    device: str
    notes: List[str] = field(default_factory=list)


def _find_docres_paths() -> tuple[Path, Path, Path]:
    repo_dir = Path(
        os.environ.get("DOCRES_REPO_DIR") or (BACKEND_ROOT / "vendor" / "DocRes")
    )
    weights_dir = Path(
        os.environ.get("DOCRES_WEIGHTS_DIR") or (BACKEND_ROOT / "models" / "docres")
    )
    docres_pkl = weights_dir / "docres.pkl"
    mbd_pkl = weights_dir / "mbd.pkl"
    # Also allow official ZZZHANG-jx/DocRes relative checkpoint paths inside repo_dir
    if not docres_pkl.exists() and (repo_dir / "checkpoints" / "docres.pkl").exists():
        docres_pkl = repo_dir / "checkpoints" / "docres.pkl"
    if not mbd_pkl.exists() and (repo_dir / "data" / "MBD" / "checkpoint" / "mbd.pkl").exists():
        mbd_pkl = repo_dir / "data" / "MBD" / "checkpoint" / "mbd.pkl"
    return repo_dir, docres_pkl, mbd_pkl


def _is_low_ram_environment() -> tuple[bool, float]:
    total_gb = float(psutil.virtual_memory().total) / (1024.0 ** 3)
    for cgroup_file in (
        Path("/sys/fs/cgroup/memory.max"),
        Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"),
    ):
        try:
            if cgroup_file.exists():
                raw = cgroup_file.read_text(encoding="utf-8").strip()
                if raw.isdigit():
                    cg_gb = int(raw) / (1024.0 ** 3)
                    if 0.05 <= cg_gb < total_gb:
                        total_gb = cg_gb
        except Exception:
            pass
    # DocRes Restormer weights (~183MB) + PyTorch runtime need >= 2.0 GB RAM
    return (total_gb < 1.8), round(total_gb, 2)


def probe_docres_capabilities() -> DocResCapabilities:
    """
    Inspect local Python, PyTorch, RAM, and DocRes pretrained weights honestly.
    Never assumes GPU or fabricates availability when weights/torch are missing.
    """
    repo_dir, docres_pkl, mbd_pkl = _find_docres_paths()
    repo_present = (repo_dir / "inference.py").exists()
    docres_ok = docres_pkl.exists() and docres_pkl.stat().st_size > 1_000_000
    mbd_ok = mbd_pkl.exists() and mbd_pkl.stat().st_size > 1_000_000

    torch_ok = False
    device = "none"
    try:
        import torch  # type: ignore

        torch_ok = True
        device = "cuda" if torch.cuda.is_available() else "cpu"
    except Exception:
        torch_ok = False
        device = "none"

    low_ram, ram_gb = _is_low_ram_environment()
    sufficient_memory = not low_ram

    missing: List[str] = []
    if not torch_ok:
        missing.append("PyTorch (torch) not installed")
    if not repo_present:
        missing.append(f"DocRes repository not found at {repo_dir}")
    if not docres_ok:
        missing.append(f"docres.pkl weights missing ({docres_pkl})")
    if not mbd_ok:
        missing.append(f"mbd.pkl weights missing ({mbd_pkl})")
    if low_ram:
        missing.append(f"Insufficient system/container RAM ({ram_gb} GB < 1.8 GB minimum)")

    available = len(missing) == 0
    reason = None if available else "; ".join(missing)

    return DocResCapabilities(
        available=available,
        torch_available=torch_ok,
        device=device,
        repo_present=repo_present,
        docres_weights_present=docres_ok,
        mbd_weights_present=mbd_ok,
        sufficient_memory=sufficient_memory,
        available_ram_gb=ram_gb,
        repo_dir=str(repo_dir),
        weights_dir=str(docres_pkl.parent),
        supported_tasks=list(DOCRES_SUPPORTED_TASKS),
        fallback_mode="opencv_stage1",
        reason=reason,
    )


def _opencv_task_fallback(bgr: np.ndarray, task: DocResTask) -> np.ndarray:
    """
    Genuine OpenCV Stage 1 fallback when DocRes hardware/weights are unavailable.
    Clearly labeled `opencv_fallback` in telemetry (never misrepresented as DocRes).
    """
    if task == "deshadowing":
        return enhance_document_image(
            bgr,
            EnhancementOptions(
                mode="color_enhanced",
                brightness=8,
                contrast=1.12,
                clahe=True,
                denoise=False,
                sharpen=False,
                normalize_background=True,
            ),
        )
    if task == "deblurring":
        return enhance_document_image(
            bgr,
            EnhancementOptions(
                mode="color_enhanced",
                brightness=0,
                contrast=1.10,
                clahe=False,
                denoise=True,
                sharpen=True,
                normalize_background=False,
            ),
        )
    if task == "binarization":
        return enhance_document_image(bgr, EnhancementOptions(mode="black_white"))
    if task in ("appearance", "end2end"):
        return enhance_document_image(
            bgr,
            EnhancementOptions(
                mode="color_enhanced",
                brightness=5,
                contrast=1.15,
                clahe=True,
                denoise=True,
                sharpen=True,
                normalize_background=True,
            ),
        )
    # dewarping: Stage 1 already applied perspective correction; don't synthesize curved warp
    return bgr.copy()


def run_docres_enhancement(bgr: np.ndarray, task: DocResTask = "appearance") -> DocResRunResult:
    """
    Execute DocRes (`ZZZHANG-jx/DocRes`) locally when installed & weights exist;
    otherwise retain Stage 1 OpenCV fallbacks without fabricating model outputs.
    """
    caps = probe_docres_capabilities()
    if not caps.available:
        fallback_img = _opencv_task_fallback(bgr, task)
        return DocResRunResult(
            image=fallback_img,
            task=task,
            executed_engine="opencv_fallback",
            fallback_used=True,
            device=caps.device,
            notes=[
                f"DocRes unavailable locally ({caps.reason}). Applied OpenCV '{task}' fallback."
            ],
        )

    repo_dir, docres_pkl, mbd_pkl = _find_docres_paths()
    with tempfile.TemporaryDirectory(prefix="smartprint_docres_") as tmp:
        tmp_dir = Path(tmp)
        in_path = tmp_dir / "input.png"
        out_dir = tmp_dir / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(in_path), bgr)

        # Ensure official checkpoint paths match if placed in shared weights_dir
        repo_ckpt = repo_dir / "checkpoints" / "docres.pkl"
        repo_mbd = repo_dir / "data" / "MBD" / "checkpoint" / "mbd.pkl"
        if not repo_ckpt.exists() and docres_pkl.exists():
            repo_ckpt.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(docres_pkl, repo_ckpt)
        if not repo_mbd.exists() and mbd_pkl.exists():
            repo_mbd.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(mbd_pkl, repo_mbd)

        cmd = [
            sys.executable,
            "inference.py",
            "--im_path",
            str(in_path),
            "--task",
            task,
            "--save_dtsprompt",
            "0",
            "--out_folder",
            str(out_dir),
        ]
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(repo_dir),
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            candidates = list(out_dir.glob("*.png")) + list(out_dir.glob("*.jpg"))
            if proc.returncode == 0 and candidates:
                res_bgr = cv2.imread(str(candidates[0]), cv2.IMREAD_COLOR)
                if res_bgr is not None and res_bgr.size > 0:
                    return DocResRunResult(
                        image=res_bgr,
                        task=task,
                        executed_engine="docres",
                        fallback_used=False,
                        device=caps.device,
                        notes=[f"Executed local DocRes ({task}) on {caps.device.upper()}."],
                    )
            logger.warning("DocRes execution fell back to OpenCV (rc=%s): %s", proc.returncode, proc.stderr[:300])
        except Exception as exc:
            logger.warning("DocRes subprocess error, using OpenCV fallback: %s", exc)

    fallback_img = _opencv_task_fallback(bgr, task)
    return DocResRunResult(
        image=fallback_img,
        task=task,
        executed_engine="opencv_fallback",
        fallback_used=True,
        device=caps.device,
        notes=[f"DocRes inference did not produce an output; retained OpenCV '{task}' fallback."],
    )
