from __future__ import annotations

import argparse
import getpass
import sys

from app.database import SessionLocal, init_db
from app.services.auth_service import create_or_update_admin
from app.services.seed_service import ensure_default_settings


def main() -> int:
    parser = argparse.ArgumentParser(description="SmartPrint Kiosk Management CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="Initialize database tables and default system/pricing settings")

    admin_cmd = sub.add_parser("create-admin", help="Create or update an admin user securely")
    admin_cmd.add_argument("--username", required=True, help="Admin username")
    admin_cmd.add_argument("--email", required=True, help="Admin email")
    admin_cmd.add_argument("--password", required=False, help="Admin password (prompted if omitted)")
    admin_cmd.add_argument("--must-change-password", action="store_true")

    args = parser.parse_args()
    init_db()
    db = SessionLocal()
    try:
        ensure_default_settings(db)
        if args.command == "init-db":
            print("Database initialized successfully.")
            return 0
        if args.command == "create-admin":
            password = args.password or getpass.getpass("Enter admin password (min 8 chars): ")
            if len(password) < 8:
                print("Error: password must be at least 8 characters.", file=sys.stderr)
                return 1
            admin = create_or_update_admin(
                db=db,
                username=args.username,
                email=args.email,
                password=password,
                must_change_password=args.must_change_password,
            )
            print(f"Admin '{admin.username}' ({admin.email}) ready.")
            return 0
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
