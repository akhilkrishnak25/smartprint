from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


@pytest.fixture(scope="session")
def test_env(tmp_path_factory):
    root = tmp_path_factory.mktemp("kiosk_test")
    db_file = root / "test_kiosk.db"
    storage_dir = root / "storage"

    os.environ["KIOSK_DATABASE_URL"] = f"sqlite:///{db_file.as_posix()}"
    os.environ["KIOSK_STORAGE_ROOT"] = str(storage_dir)
    os.environ["KIOSK_SECRET_KEY"] = "test-secret-key-for-automated-pytest-suite-0123456789"
    os.environ["KIOSK_PAYMENT_MODE"] = "test"
    os.environ["KIOSK_PRINTER_BACKEND"] = "virtual"
    os.environ["KIOSK_QUEUE_WORKER_ENABLED"] = "false"
    os.environ["KIOSK_RATE_LIMIT_PER_MINUTE"] = "0"
    os.environ["KIOSK_BOOTSTRAP_ADMIN_USERNAME"] = "testadmin"
    os.environ["KIOSK_BOOTSTRAP_ADMIN_EMAIL"] = "admin@example.local"
    os.environ["KIOSK_BOOTSTRAP_ADMIN_PASSWORD"] = "StrongTestPass!123"

    from app.config import get_settings
    get_settings.cache_clear()
    return root


@pytest.fixture()
def client(test_env):
    from app.database import SessionLocal, init_db
    from app.main import create_app
    from app.services.printer_service import get_printer_backend
    from app.services.seed_service import ensure_default_settings

    init_db()
    db = SessionLocal()
    try:
        ensure_default_settings(db)
    finally:
        db.close()

    backend = get_printer_backend()
    if hasattr(backend, "simulated_status"):
        backend.simulated_status = "online"

    app = create_app()
    with TestClient(app) as c:
        yield c
