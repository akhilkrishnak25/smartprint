from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Kiosk, PricingSettings, PrinterSettings, SystemSettings
from app.services.auth_service import bootstrap_admin_from_env


def ensure_default_settings(db: Session) -> None:
    settings = get_settings()

    if db.query(Kiosk).filter(Kiosk.id == settings.kiosk_id).count() == 0:
        db.add(
            Kiosk(
                id=settings.kiosk_id,
                name="SmartPrint Primary Terminal",
                location=settings.kiosk_location,
                is_active=True,
                queue_paused=False,
                last_heartbeat_at=datetime.now(timezone.utc),
            )
        )

    if db.query(PricingSettings).count() == 0:
        db.add(PricingSettings())

    if db.query(SystemSettings).count() == 0:
        db.add(
            SystemSettings(
                kiosk_title=settings.app_name,
                payment_mode=settings.payment_mode,
                qr_token_ttl_seconds=settings.qr_token_ttl_seconds,
                wifi_network_name=settings.wifi_network_name,
            )
        )

    if db.query(PrinterSettings).count() == 0:
        db.add(
            PrinterSettings(
                printer_name="Default System Printer",
                backend_type=settings.printer_backend,
                is_default=True,
                supports_color=True,
                supports_duplex=False,
                supported_paper_sizes=["A4", "A3", "Letter", "Legal"],
                max_copies=50,
                last_status="unknown",
            )
        )

    db.commit()
    bootstrap_admin_from_env(db)
