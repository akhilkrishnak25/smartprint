"""
Remote Windows/Linux Kiosk PC Print Agent.

Run this on the physical Kiosk PC connected to the physical printer when the
FastAPI backend is hosted in the cloud (e.g., Render). It polls the cloud
centralized print queue over HTTPS, downloads paid print-ready PDFs securely,
prints via Windows Print Spooler / CUPS, and reports live printer & job status.
"""
from __future__ import annotations

import argparse
import logging
import tempfile
import time
from pathlib import Path

import requests

from app.services.printer_service import get_printer_backend

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | pc_agent | %(message)s")
logger = logging.getLogger("pc_agent")


def run_agent_loop(server_url: str, kiosk_id: str, agent_token: str, poll_seconds: float = 2.0) -> None:
    base = server_url.rstrip("/")
    headers = {"X-Agent-Token": agent_token}
    backend = get_printer_backend()

    logger.info("Starting Kiosk PC Print Agent for %s -> %s", kiosk_id, base)
    while True:
        try:
            p_info = backend.get_printer_status(None)
            requests.post(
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

            if p_info.is_available:
                claim = requests.get(
                    f"{base}/api/agent/next-job",
                    headers=headers,
                    params={"kiosk_id": kiosk_id},
                    timeout=10,
                ).json()
                job = claim.get("job")
                if job:
                    job_id = job["id"]
                    logger.info("Claimed job %s from cloud queue.", job_id)
                    doc_res = requests.get(f"{base}/api/agent/jobs/{job_id}/document", headers=headers, timeout=30)
                    doc_res.raise_for_status()

                    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                        tf.write(doc_res.content)
                        tmp_pdf = Path(tf.name)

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
                        requests.post(
                            f"{base}/api/agent/jobs/{job_id}/status",
                            headers=headers,
                            json={
                                "printer_status": "status_unknown" if spool.status == "unknown" else spool.status,
                                "os_spool_job_id": spool.spool_job_id,
                            },
                            timeout=10,
                        )
                    except Exception as print_exc:
                        logger.exception("Printing job %s failed", job_id)
                        requests.post(
                            f"{base}/api/agent/jobs/{job_id}/status",
                            headers=headers,
                            json={"printer_status": "failed", "failure_reason": str(print_exc)},
                            timeout=10,
                        )
                    finally:
                        tmp_pdf.unlink(missing_ok=True)
        except Exception as exc:
            logger.warning("Agent loop warning: %s", exc)

        time.sleep(poll_seconds)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="SmartPrint Kiosk PC Printer Agent")
    parser.add_argument("--server", required=True, help="Cloud backend URL (e.g. https://smartprint.onrender.com)")
    parser.add_argument("--kiosk-id", default="KIOSK-01")
    parser.add_argument("--token", required=True, help="KIOSK_AGENT_TOKEN matching server env")
    parser.add_argument("--poll", type=float, default=2.0)
    args = parser.parse_args()
    run_agent_loop(args.server, args.kiosk_id, args.token, args.poll)
