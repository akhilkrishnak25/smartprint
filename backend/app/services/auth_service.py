from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import Admin

logger = logging.getLogger(__name__)
bearer_scheme = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    """Hash a password using PBKDF2-HMAC-SHA256 with a random 16-byte salt."""
    salt = secrets.token_bytes(16)
    iterations = 260_000
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, iter_str, salt_b64, dk_b64 = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = base64.b64decode(salt_b64)
        expected_dk = base64.b64decode(dk_b64)
        actual_dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(actual_dk, expected_dk)
    except Exception:
        return False


def create_access_token(admin_id: int, username: str, ttl_minutes: Optional[int] = None) -> str:
    settings = get_settings()
    ttl = ttl_minutes or settings.admin_token_ttl_minutes
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(admin_id),
        "username": username,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ttl)).timestamp()),
        "jti": secrets.token_hex(8),
    }
    payload_b64 = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).rstrip(b"=").decode()
    sig = hmac.new(settings.secret_key.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=").decode()
    return f"{payload_b64}.{sig_b64}"


def decode_access_token(token: str) -> dict:
    settings = get_settings()
    try:
        payload_b64, sig_b64 = token.split(".", 1)
        expected_sig = hmac.new(
            settings.secret_key.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256
        ).digest()
        expected_sig_b64 = base64.urlsafe_b64encode(expected_sig).rstrip(b"=").decode()
        if not hmac.compare_digest(sig_b64, expected_sig_b64):
            raise ValueError("Invalid token signature")

        padding = "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + padding))
        if int(payload.get("exp", 0)) < int(datetime.now(timezone.utc).timestamp()):
            raise ValueError("Token expired")
        return payload
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired admin session",
        ) from exc


def get_current_admin(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> Admin:
    if not credentials or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")

    payload = decode_access_token(credentials.credentials)
    admin_id = int(payload["sub"])
    admin = db.query(Admin).filter(Admin.id == admin_id, Admin.is_active.is_(True)).first()
    if not admin:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Admin account inactive or not found")
    return admin


def create_or_update_admin(
    db: Session,
    username: str,
    email: str,
    password: str,
    must_change_password: bool = False,
) -> Admin:
    existing = db.query(Admin).filter((Admin.username == username) | (Admin.email == email)).first()
    if existing:
        existing.username = username
        existing.email = email
        existing.password_hash = hash_password(password)
        existing.is_active = True
        existing.must_change_password = must_change_password
        db.commit()
        db.refresh(existing)
        return existing

    admin = Admin(
        username=username,
        email=email,
        password_hash=hash_password(password),
        is_active=True,
        must_change_password=must_change_password,
    )
    db.add(admin)
    db.commit()
    db.refresh(admin)
    return admin


def bootstrap_admin_from_env(db: Session) -> None:
    """Create initial admin ONLY when explicitly provided via environment variables."""
    settings = get_settings()
    if not (settings.bootstrap_admin_username and settings.bootstrap_admin_password):
        return
    if db.query(Admin).count() > 0:
        return
    email = settings.bootstrap_admin_email or f"{settings.bootstrap_admin_username}@localhost"
    create_or_update_admin(
        db=db,
        username=settings.bootstrap_admin_username,
        email=email,
        password=settings.bootstrap_admin_password,
        must_change_password=False,
    )
    logger.info("Bootstrapped initial admin user '%s' from environment variables.", settings.bootstrap_admin_username)
