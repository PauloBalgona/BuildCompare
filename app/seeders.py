import os
from datetime import UTC, datetime

import click
from flask import Flask, current_app

from app.extensions import db
from app.models.user import AccountStatus, User, UserRole
from app.utils.password_validation import validate_strong_password

DEMO_USERS = (
    {
        "email": "demo.customer@example.test",
        "first_name": "Demo",
        "last_name": "Customer",
        "role": UserRole.CUSTOMER.value,
        "store_name": None,
        "store_location": None,
    },
    {
        "email": "demo.owner@example.test",
        "first_name": "Demo",
        "last_name": "Owner",
        "role": UserRole.OWNER.value,
        "store_name": "BuildCompare Demo Hardware",
        "store_location": "San Fernando, Pampanga",
    },
)


def register_seed_commands(app: Flask) -> None:
    @app.cli.command("seed-demo-users")
    def seed_demo_users() -> None:
        """Create sample customer and approved owner accounts for demonstrations."""
        if not current_app.config.get("ALLOW_DEMO_SEEDING", False):
            raise click.ClickException(
                "Demo seeding is disabled. Set ALLOW_DEMO_SEEDING=true for a local/demo database."
            )

        password = os.getenv("DEMO_SEED_PASSWORD", "")
        if not password:
            raise click.ClickException(
                "Set DEMO_SEED_PASSWORD to a strong password before seeding."
            )

        password_error = validate_strong_password(password)
        if password_error:
            raise click.ClickException(password_error)

        demo_emails = [user["email"] for user in DEMO_USERS]
        existing_emails = set(
            db.session.scalars(
                db.select(User.email).where(User.email.in_(demo_emails))
            ).all()
        )

        created_count = 0
        skipped_count = 0
        for demo_user in DEMO_USERS:
            if demo_user["email"] in existing_emails:
                skipped_count += 1
                continue

            user = User(
                **demo_user,
                account_status=AccountStatus.APPROVED.value,
                is_active=True,
            )
            if user.role == UserRole.OWNER.value:
                user.verification_method = "demo_seed"
                user.verification_notes = "Created by the local demo seeder."
                user.verified_at = datetime.now(UTC)

            user.set_password(password)
            db.session.add(user)
            created_count += 1

        db.session.commit()
        click.echo(
            f"Created {created_count} demo account(s); "
            f"left {skipped_count} existing account(s) unchanged."
        )
        click.echo("Demo customer: demo.customer@example.test")
        click.echo("Demo owner: demo.owner@example.test")
