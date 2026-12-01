from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.database import SessionLocal, get_db
from app.models import PrintJob
from app.services.queue_worker import get_queue_metrics_for_job, job_event_bus
from app.services.session_service import session_manager

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/events", tags=["events"])


def _build_job_event_payload(db: Session, job: PrintJob) -> str:
    metrics = get_queue_metrics_for_job(db, job)
    data = {
        "job_id": job.id,
        "source_mode": job.source_mode,
        "status": job.status,
        "payment_status": job.payment_status,
        "printer_status": job.printer_status,
        "printer_name": job.printer_name,
        "queue_position": metrics["queue_position"],
        "jobs_ahead": metrics["jobs_ahead"],
        "estimated_wait_seconds": metrics["estimated_wait_seconds"],
        "total_in_queue": metrics["total_in_queue"],
        "failure_reason": job.failure_reason,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
        "completed_at": job.completed_at.isoformat() if job.completed_at else None,
    }
    return f"data: {json.dumps(data)}\n\n"


@router.get("/jobs/{job_id}")
async def stream_job_status(
    job_id: str,
    session_id: str = Query(..., min_length=5),
    db: Session = Depends(get_db),
):
    """
    Server-Sent Events (SSE) stream providing real-time queue position, jobs ahead,
    estimated wait time, and printing status for a customer's own print job.
    """
    session_manager.ensure_session_exists(session_id, db=db)
    job = db.query(PrintJob).filter(PrintJob.id == job_id, PrintJob.session_id == session_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Print job not found for this session.")

    async def event_generator():
        q = job_event_bus.subscribe()
        try:
            # Emit initial state immediately
            init_db_s = SessionLocal()
            try:
                cur_job = init_db_s.query(PrintJob).filter(PrintJob.id == job_id).first()
                if cur_job:
                    yield _build_job_event_payload(init_db_s, cur_job)
            finally:
                init_db_s.close()

            while True:
                try:
                    await asyncio.wait_for(q.get(), timeout=4.0)
                except asyncio.TimeoutError:
                    pass

                loop_db = SessionLocal()
                try:
                    cur_job = loop_db.query(PrintJob).filter(PrintJob.id == job_id).first()
                    if not cur_job:
                        break
                    yield _build_job_event_payload(loop_db, cur_job)
                    if cur_job.status in {"completed", "cancelled"}:
                        break
                finally:
                    loop_db.close()
        finally:
            job_event_bus.unsubscribe(q)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
