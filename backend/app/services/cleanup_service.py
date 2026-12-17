from __future__ import annotations

import logging
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import PrintJob, SystemSettings
from app.services.audit_service import record_audit
from app.services.job_state_machine import ACTIVE_FILE_LOCK_STATUSES, JobStatus
from app.services.session_service import session_manager

logger = logging.getLogger(__name__)


def cleanup_job_files(db: Session, job: PrintJob, reason: str = "retention_policy") -> bool:
    """
    Safely delete temporary original, working, adjusted, and print-ready files
    for a print job ONLY when it is no longer actively queued or printing.
    """
    if job.files_cleaned_up:
        return False
    if job.status in ACTIVE_FILE_LOCK_STATUSES:
        return False

    paths = [
        job.original_file_path,
        job.working_pdf_path,
        job.adjusted_pdf_path,
        job.print_ready_pdf_path,
    ]
    for p_str in paths:
        if p_str:
            p = Path(p_str)
            if p.exists() and p.is_file():
                try:
                    p.unlink()
                except Exception as exc:
                    logger.warning("Could not delete file %s: %s", p, exc)

    for page in job.pages:
        for prev in (page.original_preview_path, page.adjusted_preview_path):
            if prev:
                pp = Path(prev)
                if pp.exists() and pp.is_file():
                    try:
                        pp.unlink()
                    except Exception:
                        pass
                edge_prev = pp.parent / f"page_{page.page_number}_edges.png"
                if edge_prev.exists() and edge_prev.is_file():
                    try:
                        edge_prev.unlink()
                    except Exception:
                        pass

    if job.adjusted_pdf_path:
        adj_dir = Path(job.adjusted_pdf_path).parent
        for extra_name in ("ai_state.json", "cv_state.json"):
            extra_f = adj_dir / extra_name
            if extra_f.exists() and extra_f.is_file():
                try:
                    extra_f.unlink()
                except Exception:
                    pass
        for extra_f in adj_dir.glob("cv_*.png"):
            try:
                extra_f.unlink()
            except Exception:
                pass
    if job.working_pdf_path:
        for extra_f in Path(job.working_pdf_path).parent.glob("cv_*.png"):
            try:
                extra_f.unlink()
            except Exception:
                pass

    job.files_cleaned_up = True
    job.original_file_path = None
    job.working_pdf_path = None
    job.adjusted_pdf_path = None
    job.print_ready_pdf_path = None
    record_audit(
        db,
        actor_type="system",
        action="files_cleaned_up",
        resource_type="print_job",
        resource_id=job.id,
        details={"reason": reason},
    )
    return True


def run_cleanup_cycle(db: Session) -> int:
    """
    Periodic privacy cleanup:
    1. Completed/Failed/Cancelled jobs past retention -> remove temporary files.
    2. Abandoned uploaded/awaiting jobs past abandoned_upload_minutes -> cancel & wipe.
    3. Empty or orphan session directories with no active locked print jobs -> wipe.
    """
    sys_settings = db.query(SystemSettings).first()
    retention_mins = sys_settings.file_retention_minutes if sys_settings else 5
    abandoned_mins = sys_settings.abandoned_upload_minutes if sys_settings else 10
    now = datetime.now(timezone.utc)
    cleaned_count = 0

    # 1. Clean finished jobs past retention (completed jobs clean immediately after brief receipt window or retention)
    retention_cutoff = now - timedelta(minutes=retention_mins)
    finished_jobs = (
        db.query(PrintJob)
        .filter(
            PrintJob.files_cleaned_up.is_(False),
            PrintJob.status.in_([JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED]),
        )
        .all()
    )
    for job in finished_jobs:
        ref_time = job.completed_at or job.updated_at
        if ref_time.tzinfo is None:
            ref_time = ref_time.replace(tzinfo=timezone.utc)
        # Completed jobs can be wiped right after retention_mins (or immediately on explicit session reset)
        if ref_time <= retention_cutoff:
            if cleanup_job_files(db, job, reason="post_job_retention"):
                cleaned_count += 1

    # 2. Clean abandoned jobs (never paid/submitted)
    abandoned_cutoff = now - timedelta(minutes=abandoned_mins)
    abandoned_jobs = (
        db.query(PrintJob)
        .filter(
            PrintJob.files_cleaned_up.is_(False),
            PrintJob.status.in_(
                [JobStatus.UPLOADED, JobStatus.PROCESSING, JobStatus.AWAITING_CONFIRMATION, JobStatus.AWAITING_PAYMENT]
            ),
        )
        .all()
    )
    for job in abandoned_jobs:
        upd = job.updated_at.replace(tzinfo=timezone.utc) if job.updated_at.tzinfo is None else job.updated_at
        if upd <= abandoned_cutoff:
            job.status = JobStatus.CANCELLED
            job.failure_reason = "Abandoned session timed out."
            if cleanup_job_files(db, job, reason="abandoned_timeout"):
                cleaned_count += 1

    db.commit()

    # 3. Clean orphan session folders on disk that have no active locked jobs
    sessions_root = get_settings().sessions_path
    if sessions_root.exists():
        active_sessions = {
            row[0]
            for row in db.query(PrintJob.session_id)
            .filter(PrintJob.status.in_(ACTIVE_FILE_LOCK_STATUSES))
            .all()
        }
        for child in sessions_root.iterdir():
            if not child.is_dir():
                continue
            sid = child.name
            if sid in active_sessions:
                continue
            # If folder has no uncleaned DB jobs and is older than abandoned_mins, delete it
            has_uncleaned = (
                db.query(PrintJob.id)
                .filter(PrintJob.session_id == sid, PrintJob.files_cleaned_up.is_(False))
                .first()
                is not None
            )
            if not has_uncleaned:
                mtime = datetime.fromtimestamp(child.stat().st_mtime, tz=timezone.utc)
                if mtime <= now - timedelta(minutes=1) or session_manager.is_expired(sid, abandoned_mins * 60):
                    shutil.rmtree(child, ignore_errors=True)

    return cleaned_count
