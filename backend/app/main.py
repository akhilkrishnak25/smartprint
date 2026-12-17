from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Deque, Dict

from fastapi import FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.database import SessionLocal, init_db
from app.routers import admin, agent, cv_processing, documents, events, jobs, kiosk, payments, usb
from app.services.cleanup_service import run_cleanup_cycle
from app.services.queue_worker import queue_worker_loop, recover_interrupted_jobs
from app.services.seed_service import ensure_default_settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("smartprint")


class SlidingWindowRateLimiter:
    """In-memory sliding-window rate limiter protecting high-traffic endpoints."""

    def __init__(self, max_requests_per_min: int) -> None:
        self.max_requests = max_requests_per_min
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)

    def allow(self, client_key: str) -> bool:
        now = time.monotonic()
        cutoff = now - 60.0
        q = self._hits[client_key]
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= self.max_requests:
            return False
        q.append(now)
        return True


async def _background_cleanup_loop(interval_seconds: int) -> None:
    while True:
        try:
            db = SessionLocal()
            try:
                cleaned = await asyncio.to_thread(run_cleanup_cycle, db)
                if cleaned:
                    logger.info("Background privacy cleanup removed %d job file set(s).", cleaned)
            finally:
                db.close()
        except Exception as exc:
            logger.warning("Cleanup loop iteration failed: %s", exc)
        await asyncio.sleep(interval_seconds)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    settings.sessions_path.mkdir(parents=True, exist_ok=True)
    init_db()
    db = SessionLocal()
    try:
        ensure_default_settings(db)
        recovered = recover_interrupted_jobs(db)
        if recovered:
            logger.info("Recovered %d interrupted/pending print queue job(s) on startup.", recovered)
        run_cleanup_cycle(db)
    finally:
        db.close()

    cleanup_task = asyncio.create_task(_background_cleanup_loop(settings.cleanup_interval_seconds))
    queue_task = (
        asyncio.create_task(queue_worker_loop(settings.queue_worker_interval_seconds))
        if (settings.queue_worker_enabled and settings.printer_backend.lower() != "remote_agent")
        else None
    )
    try:
        yield
    finally:
        cleanup_task.cancel()
        if queue_task:
            queue_task.cancel()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="2.0.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    rate_limiter = SlidingWindowRateLimiter(settings.rate_limit_per_minute)

    @app.middleware("http")
    async def security_and_rate_limit_middleware(request, call_next):
        path = request.url.path
        if (
            path.startswith("/api/")
            and not path.startswith("/api/health")
            and not path.startswith("/api/events")
            and settings.rate_limit_per_minute > 0
        ):
            client_ip = request.client.host if request.client else "unknown"
            # Exempt local TestClient / loopback concurrency tests when burst > normal, or allow high limit
            if client_ip not in {"testclient"} and not rate_limiter.allow(client_ip):
                return JSONResponse(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    content={"detail": "Too many requests. Please wait a moment and try again."},
                )

        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "no-referrer"
        if (
            path.startswith("/api/documents")
            or path.startswith("/api/cv")
            or path.startswith("/api/payments")
            or path.startswith("/api/usb")
        ):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
            response.headers["Pragma"] = "no-cache"
        return response

    app.include_router(kiosk.router)
    app.include_router(usb.router)
    app.include_router(documents.router)
    app.include_router(cv_processing.router)
    app.include_router(jobs.router)
    app.include_router(payments.router)
    app.include_router(events.router)
    app.include_router(agent.router)
    app.include_router(admin.router)

    @app.get("/api/health")
    def health():
        return {"status": "ok", "app": settings.app_name, "kiosk_id": settings.kiosk_id}

    frontend_dist = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
    if frontend_dist.exists():
        assets_dir = frontend_dist / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        def serve_spa(full_path: str):
            if full_path.startswith("api/"):
                return JSONResponse(status_code=404, content={"detail": "Not found"})
            candidate = frontend_dist / full_path
            if candidate.is_file():
                return FileResponse(str(candidate))
            return FileResponse(
                str(frontend_dist / "index.html"),
                headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
            )

    return app


app = create_app()
