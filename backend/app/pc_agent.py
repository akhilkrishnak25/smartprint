"""
Outbound Kiosk Controller Agent (Windows PC or Raspberry Pi).

Connects outbound over HTTPS + WebSockets to the hosted cloud FastAPI backend
(no inbound port required on the kiosk device). Authenticates with a unique
per-kiosk device credential, monitors the physical printer, downloads paid jobs
with automatic retry, submits them to Windows Print Spooler / CUPS, and reports
real printing status back to the cloud queue.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import tempfile
import threading
import time
from pathlib import Path

import requests
import websockets

from app.services.printer_service import get_printer_backend

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | kiosk_controller | %(message)s")
logger = logging.getLogger("kiosk_controller")


def _send_heartbeat(http: requests.Session, base: str, headers: dict, kiosk_id: str, backend):
    p_info = backend.get_printer_status(None)
    http.post(
        f"{base}/api/agent/heartbeat",
        headers=headers,
        json={
            "kiosk_id": kiosk_id,
            "printer_name": p_info.printer_name,
            "status": p_info.status,
            "is_available": p_info.is_available,
            "message": p_info.message,
            "supports_color": p_info.supports_color,
            "supports_duplex": p_info.supports_duplex,
            "supported_paper_sizes": p_info.supported_paper_sizes,
            "max_copies": 50,
        },
        timeout=10,
    )
    return p_info


def _download_with_retry(
    http: requests.Session, base: str, headers: dict, job_id: str, kiosk_id: str, max_retries: int = 2
) -> Path:
    last_err: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            res = http.get(
                f"{base}/api/agent/jobs/{job_id}/document",
                headers=headers,
                params={"kiosk_id": kiosk_id},
                timeout=45,
            )
            if res.status_code in {400, 404, 410}:
                raise RuntimeError(f"HTTP {res.status_code}: {res.text[:160]}")
            res.raise_for_status()
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                tf.write(res.content)
                return Path(tf.name)
        except Exception as exc:
            last_err = exc
            logger.warning("Download attempt %d/%d failed for %s: %s", attempt, max_retries, job_id, exc)
            if "HTTP 400:" in str(exc) or "HTTP 404:" in str(exc) or "HTTP 410:" in str(exc):
                break
            if attempt < max_retries:
                time.sleep(0.6)
    raise RuntimeError(f"Document download failed after {max_retries} attempts: {last_err}")


def _report_job_status(
    http: requests.Session,
    base: str,
    headers: dict,
    job_id: str,
    kiosk_id: str,
    printer_status: str,
    os_spool_job_id: str | None = None,
    failure_reason: str | None = None,
) -> None:
    payload: dict = {"printer_status": printer_status}
    if os_spool_job_id:
        payload["os_spool_job_id"] = os_spool_job_id
    if failure_reason:
        payload["failure_reason"] = failure_reason
    res = http.post(
        f"{base}/api/agent/jobs/{job_id}/status",
        headers=headers,
        params={"kiosk_id": kiosk_id},
        json=payload,
        timeout=10,
    )
    res.raise_for_status()


def _await_terminal_spool_status(backend, printer_name: str, spool, timeout_seconds: float = 90.0):
    """Poll the OS spooler until a submitted job reaches a terminal state or leaves the spooler."""
    current = spool
    deadline = time.monotonic() + timeout_seconds
    polls = 0
    while current.status in {"submitted", "processing"} and time.monotonic() < deadline:
        time.sleep(0.5 if polls < 10 else 1.0)
        polls += 1
        current = backend.get_job_status(printer_name, current.spool_job_id)
    return current


def _process_one_cycle(http: requests.Session, base: str, kiosk_id: str, agent_token: str) -> bool:
    headers = {"X-Agent-Token": agent_token, "X-Kiosk-ID": kiosk_id}
    backend = get_printer_backend()

    p_info = _send_heartbeat(http, base, headers, kiosk_id, backend)
    if not p_info.is_available:
        return False

    claim_res = http.get(
        f"{base}/api/agent/next-job",
        headers=headers,
        params={"kiosk_id": kiosk_id},
        timeout=10,
    )
    claim_res.raise_for_status()
    job = claim_res.json().get("job")
    if not job:
        return False

    job_id = job["id"]
    logger.info("[%s] Claimed authorized job %s from cloud queue.", kiosk_id, job_id)

    tmp_pdf: Path | None = None
    try:
        tmp_pdf = _download_with_retry(http, base, headers, job_id, kiosk_id)
    except Exception as dl_exc:
        _report_job_status(http, base, headers, job_id, kiosk_id, "download_failed", failure_reason=str(dl_exc))
        return True

    try:
        spool = backend.submit_pdf(
            printer_name=p_info.printer_name,
            pdf_path=tmp_pdf,
            job_title=f"SmartPrint-{job_id}",
            copies=job["copies"],
            color_mode=job["color_mode"],
            print_side=job["print_side"],
            paper_size=job["paper_size"],
        )
        initial_status = "status_unknown" if spool.status == "unknown" else spool.status
        _report_job_status(http, base, headers, job_id, kiosk_id, initial_status, os_spool_job_id=spool.spool_job_id)

        final_spool = _await_terminal_spool_status(backend, p_info.printer_name, spool)
        if final_spool.status == "completed":
            _report_job_status(http, base, headers, job_id, kiosk_id, "completed", os_spool_job_id=spool.spool_job_id)
            logger.info("[%s] Job %s confirmed completed by spooler.", kiosk_id, job_id)
        elif final_spool.status in {"failed", "cancelled"}:
            _report_job_status(
                http,
                base,
                headers,
                job_id,
                kiosk_id,
                "failed",
                os_spool_job_id=spool.spool_job_id,
                failure_reason=final_spool.raw_status,
            )
            logger.warning("[%s] Job %s %s: %s", kiosk_id, job_id, final_spool.status, final_spool.raw_status)
        else:
            # Driver removed the job from spooler without explicit confirmation; unblock queue cleanly.
            _report_job_status(http, base, headers, job_id, kiosk_id, "status_unknown", os_spool_job_id=spool.spool_job_id)
            logger.info("[%s] Job %s left spooler (status_unknown); queue unblocked.", kiosk_id, job_id)
    except Exception as print_exc:
        logger.exception("[%s] Printing job %s failed", kiosk_id, job_id)
        _report_job_status(http, base, headers, job_id, kiosk_id, "failed", failure_reason=str(print_exc))
    finally:
        if tmp_pdf:
            tmp_pdf.unlink(missing_ok=True)
    return True


async def _ws_listener(server_url: str, kiosk_id: str, agent_token: str, wake_event: threading.Event) -> None:
    ws_base = server_url.rstrip("/").replace("https://", "wss://").replace("http://", "ws://")
    ws_url = f"{ws_base}/api/agent/ws?kiosk_id={kiosk_id}"
    while True:
        try:
            async with websockets.connect(
                ws_url,
                additional_headers={"X-Agent-Token": agent_token},
                ping_interval=20,
                ping_timeout=20,
            ) as ws:
                logger.info("[%s] Outbound WebSocket connected to cloud queue.", kiosk_id)
                wake_event.set()
                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                        if msg.get("event") in {"queue_update", "connected"}:
                            wake_event.set()
                    except Exception:
                        pass
        except Exception as exc:
            logger.warning("[%s] Outbound WebSocket reconnecting in 5s: %s", kiosk_id, exc)
            await asyncio.sleep(5)


def run_agent_loop(server_url: str, kiosk_id: str, agent_token: str, poll_seconds: float = 3.0) -> None:
    base = server_url.rstrip("/")
    wake_event = threading.Event()

    def _run_ws():
        asyncio.run(_ws_listener(base, kiosk_id, agent_token, wake_event))

    ws_thread = threading.Thread(target=_run_ws, daemon=True)
    ws_thread.start()

    logger.info("Starting Kiosk Controller [%s] -> %s", kiosk_id, base)
    http = requests.Session()
    while True:
        processed = False
        try:
            processed = _process_one_cycle(http, base, kiosk_id, agent_token)
        except Exception as exc:
            logger.warning("[%s] Controller connectivity warning: %s", kiosk_id, exc)
            http.close()
            http = requests.Session()
        if not processed:
            wake_event.wait(timeout=poll_seconds)
            wake_event.clear()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="SmartPrint Outbound Kiosk Controller (PC / Raspberry Pi)")
    parser.add_argument("--server", required=True, help="Cloud backend HTTPS URL (e.g. https://smartprint.onrender.com)")
    parser.add_argument("--kiosk-id", default="KIOSK-01")
    parser.add_argument("--token", required=True, help="Unique kiosk device token or KIOSK_AGENT_TOKEN")
    parser.add_argument("--poll", type=float, default=3.0)
    args = parser.parse_args()
    run_agent_loop(args.server, args.kiosk_id, args.token, args.poll)
