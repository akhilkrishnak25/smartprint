from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, Set

from app.models import PrintJob


class JobStatus:
    UPLOADED = "uploaded"
    PROCESSING = "processing"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    AWAITING_PAYMENT = "awaiting_payment"
    PAYMENT_SUCCESSFUL = "payment_successful"
    QUEUED = "queued"
    PRINTING = "printing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


ALLOWED_TRANSITIONS: Dict[str, Set[str]] = {
    JobStatus.UPLOADED: {JobStatus.PROCESSING, JobStatus.FAILED, JobStatus.CANCELLED},
    JobStatus.PROCESSING: {JobStatus.AWAITING_CONFIRMATION, JobStatus.FAILED, JobStatus.CANCELLED},
    JobStatus.AWAITING_CONFIRMATION: {JobStatus.AWAITING_PAYMENT, JobStatus.PROCESSING, JobStatus.CANCELLED, JobStatus.FAILED},
    JobStatus.AWAITING_PAYMENT: {JobStatus.PAYMENT_SUCCESSFUL, JobStatus.AWAITING_CONFIRMATION, JobStatus.FAILED, JobStatus.CANCELLED},
    JobStatus.PAYMENT_SUCCESSFUL: {JobStatus.QUEUED, JobStatus.FAILED, JobStatus.CANCELLED},
    JobStatus.QUEUED: {JobStatus.PRINTING, JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED},
    JobStatus.PRINTING: {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED},
    JobStatus.FAILED: {JobStatus.QUEUED, JobStatus.CANCELLED},  # Retry eligible failed job without double charging
    JobStatus.COMPLETED: set(),
    JobStatus.CANCELLED: set(),
}

ACTIVE_FILE_LOCK_STATUSES: Set[str] = {
    JobStatus.PAYMENT_SUCCESSFUL,
    JobStatus.QUEUED,
    JobStatus.PRINTING,
}


class InvalidStateTransitionError(ValueError):
    pass


def transition_job_status(job: PrintJob, target_status: str, reason: str | None = None) -> PrintJob:
    current = job.status
    if current == target_status:
        return job

    allowed = ALLOWED_TRANSITIONS.get(current, set())
    if target_status not in allowed:
        raise InvalidStateTransitionError(
            f"Cannot transition print job {job.id} from '{current}' to '{target_status}'"
        )

    job.status = target_status
    if reason is not None:
        job.failure_reason = reason
    if target_status == JobStatus.COMPLETED:
        job.completed_at = datetime.now(timezone.utc)
    return job
