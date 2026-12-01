from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import CustomerSession, Kiosk, SystemSettings

logger = logging.getLogger(__name__)


class SessionManager:
    """Manages isolated ephemeral customer session folders and DB-backed session validation."""

    def _session_dir(self, session_id: str) -> Path:
        settings = get_settings()
        safe_id = "".join(ch for ch in session_id if ch.isalnum() or ch in ("-", "_"))
        if not safe_id or safe_id != session_id:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid session ID")
        return settings.sessions_path / safe_id

    def _ensure_dirs(self, session_id: str) -> Path:
        root = self._session_dir(session_id)
        for sub in ("original", "working", "adjusted", "previews", "print_ready", "receipts"):
            (root / sub).mkdir(parents=True, exist_ok=True)
        return root

    def _resolve_valid_kiosk(self, db: Session, kiosk_id: Optional[str]) -> Kiosk:
        settings = get_settings()
        kid = (kiosk_id or settings.kiosk_id).strip()
        kiosk = db.query(Kiosk).filter(Kiosk.id == kid).first()
        if not kiosk:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Kiosk '{kid}' is not registered.",
            )
        if not kiosk.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Kiosk '{kid}' is currently disabled.",
            )
        return kiosk

    def create_session(
        self,
        db: Session,
        *,
        source_mode: str = "usb",
        kiosk_id: Optional[str] = None,
        client_ip: Optional[str] = None,
    ) -> tuple[CustomerSession, datetime]:
        kiosk = self._resolve_valid_kiosk(db, kiosk_id)
        session_id = f"sess_{secrets.token_urlsafe(24)}"
        now = datetime.now(timezone.utc)

        row = CustomerSession(
            session_id=session_id,
            kiosk_id=kiosk.id,
            source_mode=source_mode if source_mode in ("usb", "mobile") else "usb",
            status="active",
            client_ip=client_ip,
            last_seen_at=now,
            created_at=now,
        )
        db.add(row)
        db.commit()
        db.refresh(row)

        self._ensure_dirs(session_id)
        return row, now

    def build_permanent_qr_url(self, kiosk_id: str, request_base_url: str = "") -> str:
        settings = get_settings()
        base_url = settings.get_public_base_url(request_base_url)
        return f"{base_url}/m?{urlencode({'kiosk': kiosk_id})}"

    def create_qr_token(
        self,
        db: Session,
        *,
        kiosk_id: Optional[str] = None,
        request_base_url: str = "",
    ) -> dict:
        settings = get_settings()
        kiosk = self._resolve_valid_kiosk(db, kiosk_id)
        sys_cfg = db.query(SystemSettings).first()
        ttl = sys_cfg.qr_token_ttl_seconds if sys_cfg else settings.qr_token_ttl_seconds
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=ttl)

        token_raw = secrets.token_urlsafe(24)
        token_hash = hashlib.sha256(token_raw.encode("utf-8")).hexdigest()

        row = CustomerSession(
            session_id=f"qrpend_{secrets.token_hex(12)}",
            kiosk_id=kiosk.id,
            source_mode="mobile",
            qr_token_id=token_hash,
            qr_expires_at=expires_at,
            status="pending_qr",
            last_seen_at=now,
            created_at=now,
        )
        db.add(row)
        db.commit()

        sig = hmac.new(settings.secret_key.encode("utf-8"), f"{token_raw}.{kiosk.id}".encode("utf-8"), hashlib.sha256).hexdigest()[:16]
        qr_code_token = f"{token_raw}.{sig}"
        base_url = settings.get_public_base_url(request_base_url)
        mobile_url = f"{base_url}/m?{urlencode({'qr': qr_code_token, 'kiosk': kiosk.id})}"

        return {
            "qr_token": qr_code_token,
            "kiosk_id": kiosk.id,
            "mobile_url": mobile_url,
            "expires_in_seconds": ttl,
            "expires_at": expires_at,
        }

    def exchange_qr_token(
        self,
        db: Session,
        *,
        qr_token: str,
        kiosk_id: Optional[str] = None,
        client_ip: Optional[str] = None,
    ) -> CustomerSession:
        settings = get_settings()
        if "." not in qr_token:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid QR token format.")
        token_raw, sig = qr_token.rsplit(".", 1)
        kid = kiosk_id or settings.kiosk_id
        expected_sig = hmac.new(settings.secret_key.encode("utf-8"), f"{token_raw}.{kid}".encode("utf-8"), hashlib.sha256).hexdigest()[:16]
        if not hmac.compare_digest(sig, expected_sig):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or tampered QR code.")

        token_hash = hashlib.sha256(token_raw.encode("utf-8")).hexdigest()
        row = db.query(CustomerSession).filter(CustomerSession.qr_token_id == token_hash).first()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="QR session not found.")

        now = datetime.now(timezone.utc)
        exp = row.qr_expires_at
        if exp and exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)

        if row.status == "active":
            if exp and exp < now:
                row.status = "expired"
                db.commit()
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired. Please scan the kiosk QR code again.")
            row.last_seen_at = now
            db.commit()
            self._ensure_dirs(row.session_id)
            return row

        if row.status != "pending_qr":
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="This QR session is no longer active.")

        if exp and exp < now:
            row.status = "expired"
            db.commit()
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="QR code expired. Please scan the kiosk QR code again.")

        new_session_id = f"sess_mob_{secrets.token_urlsafe(20)}"
        row.session_id = new_session_id
        row.status = "active"
        row.client_ip = client_ip
        row.last_seen_at = now
        row.qr_expires_at = now + timedelta(minutes=20)
        db.commit()
        db.refresh(row)

        self._ensure_dirs(new_session_id)
        return row

    def touch_session(self, session_id: str, timeout_seconds: int = 180, db: Optional[Session] = None) -> Path:
        root = self._session_dir(session_id)
        if db is not None:
            row = db.query(CustomerSession).filter(CustomerSession.session_id == session_id).first()
            if not row or row.status != "active":
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Kiosk session is closed or expired.")
            now = datetime.now(timezone.utc)
            last_seen = row.last_seen_at.replace(tzinfo=timezone.utc) if row.last_seen_at.tzinfo is None else row.last_seen_at
            effective_timeout = max(timeout_seconds, 900) if row.source_mode == "mobile" else timeout_seconds
            if (now - last_seen) > timedelta(seconds=effective_timeout):
                row.status = "expired"
                db.commit()
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session timed out due to inactivity.")
            row.last_seen_at = now
            db.commit()

        if not root.exists():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Kiosk session not found")
        return root

    def get_session_dir(self, session_id: str) -> Path:
        return self._session_dir(session_id)

    def ensure_session_exists(self, session_id: str, db: Optional[Session] = None) -> Path:
        return self.touch_session(session_id, timeout_seconds=180, db=db)

    def get_session_record(self, db: Session, session_id: str) -> Optional[CustomerSession]:
        return db.query(CustomerSession).filter(CustomerSession.session_id == session_id).first()

    def destroy_session_files(self, session_id: str) -> bool:
        root = self._session_dir(session_id)
        if root.exists():
            shutil.rmtree(root, ignore_errors=True)
            logger.info("Deleted temporary session files for %s", session_id)
            return True
        return False

    def is_expired(self, session_id: str, timeout_seconds: int, db: Optional[Session] = None) -> bool:
        if db is None:
            return False
        row = db.query(CustomerSession).filter(CustomerSession.session_id == session_id).first()
        if not row:
            return True
        if row.status in ("expired", "closed"):
            return True
        now = datetime.now(timezone.utc)
        last_seen = row.last_seen_at.replace(tzinfo=timezone.utc) if row.last_seen_at.tzinfo is None else row.last_seen_at
        return (now - last_seen) > timedelta(seconds=timeout_seconds)


session_manager = SessionManager()


def require_kiosk_session(
    x_kiosk_session: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> str:
    if not x_kiosk_session:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing X-Kiosk-Session header")
    sys_cfg = db.query(SystemSettings).first()
    timeout = sys_cfg.session_timeout_seconds if sys_cfg else 180
    session_manager.touch_session(x_kiosk_session, timeout_seconds=timeout, db=db)
    return x_kiosk_session
