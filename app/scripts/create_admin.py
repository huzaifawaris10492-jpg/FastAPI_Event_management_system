"""Create (or promote) an administrator.

Usage:  python -m app.scripts.create_admin --email admin@example.com --name "Admin"
The password is read from the ADMIN_PASSWORD environment variable or prompted for.
"""

import argparse
import asyncio
import getpass
import os
import sys

from email_validator import EmailNotValidError, validate_email
from pydantic import ValidationError

from app.core.security import hash_password
from app.database.session import dispose_engine, get_sessionmaker, init_engine
from app.models import User
from app.models.enums import Role
from app.repositories import users as users_repo
from app.schemas.auth import validate_password_strength


async def create_admin(email: str, name: str, password: str) -> str:
    init_engine()
    try:
        async with get_sessionmaker()() as session:
            user = await users_repo.get_by_email(session, email)
            if user is None:
                session.add(User(name=name, email=email, password_hash=hash_password(password), role=Role.admin))
                outcome = "created"
            else:
                user.role, user.is_active = Role.admin, True
                outcome = "promoted"
            await session.commit()
            return outcome
    finally:
        await dispose_engine()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", default="Administrator")
    args = parser.parse_args()
    password = os.environ.get("ADMIN_PASSWORD") or getpass.getpass("Password: ")
    try:
        # check_deliverability=False: this script is for local/dev admin
        # creation, where addresses like admin@company.test or
        # admin@myapp.local are common and intentional. Deliverability
        # checks (DNS/MX lookups) reject those by default, which is the
        # right behaviour for real user-facing registration but wrong
        # here. Real registration still goes through NormalizedEmail in
        # app/schemas/common.py with deliverability checks ON — this
        # script alone is the exception.
        email_info = validate_email(args.email, check_deliverability=False)
        email = email_info.normalized
        validate_password_strength(password)
        if len(password) < 8:
            raise ValueError("Password must be at least 8 characters.")
    except (EmailNotValidError, ValidationError, ValueError) as exc:
        print(f"Invalid input: {exc}", file=sys.stderr)
        return 2
    print(f"Admin {email} {asyncio.run(create_admin(email, args.name.strip(), password))}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())