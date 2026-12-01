from __future__ import annotations

import os
import secrets
import socket
from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent


def detect_lan_ip() -> str:
    """Detect the local LAN IPv4 address for local Wi-Fi QR URL generation."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    try:
        hostname_ip = socket.gethostbyname(socket.gethostname())
        if hostname_ip and not hostname_ip.startswith("127."):
            return hostname_ip
    except Exception:
        pass
    return "127.0.0.1"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        env_prefix="KIOSK_",
        extra="ignore",
    )

    app_name: str = "SmartPrint Kiosk"
    kiosk_id: str = "KIOSK-01"
    kiosk_location: str = "Main Lobby"
    env: str = "development"
    secret_key: str = Field(default_factory=lambda: os.environ.get("KIOSK_SECRET_KEY") or secrets.token_hex(32))
    webhook_secret: str = Field(default_factory=lambda: os.environ.get("KIOSK_WEBHOOK_SECRET") or "")
    agent_token: str = Field(default_factory=lambda: os.environ.get("KIOSK_AGENT_TOKEN") or "")
    database_url: str = Field(
        default_factory=lambda: (
            os.environ.get("KIOSK_DATABASE_URL")
            or os.environ.get("DATABASE_URL")
            or f"sqlite:///{(BASE_DIR / 'data' / 'kiosk.db').as_posix()}"
        )
    )
    storage_root: str = str(BASE_DIR / "storage")

    # Local Wi-Fi / Mobile base URL (e.g. "http://192.168.1.50:8000"); auto-detected if empty
    public_base_url: str = ""
    server_port: int = 8000
    wifi_network_name: str = "SmartPrint-Kiosk-WiFi"

    payment_mode: str = "test"  # "test" | "upi_gateway"
    merchant_upi_id: str = ""
    merchant_name: str = "SmartPrint Kiosk"

    printer_backend: str = "auto"  # "auto" | "windows" | "cups" | "virtual"
    usb_test_root: str = ""  # Optional local test path ONLY for automated tests

    bootstrap_admin_username: str = ""
    bootstrap_admin_email: str = ""
    bootstrap_admin_password: str = ""

    cors_origins: str = "*"

    admin_token_ttl_minutes: int = 480
    qr_token_ttl_seconds: int = 300
    cleanup_interval_seconds: int = 30
    printer_poll_interval_seconds: int = 5
    queue_worker_interval_seconds: float = 1.0
    queue_worker_enabled: bool = True
    rate_limit_per_minute: int = 240

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def storage_path(self) -> Path:
        p = Path(self.storage_root)
        if not p.is_absolute():
            p = (BASE_DIR / p).resolve()
        return p

    @property
    def sessions_path(self) -> Path:
        return self.storage_path / "sessions"

    def get_mobile_base_url(self) -> str:
        if self.public_base_url.strip():
            return self.public_base_url.strip().rstrip("/")
        render_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip()
        if render_url:
            return render_url.rstrip("/")
        return f"http://{detect_lan_ip()}:{self.server_port}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
