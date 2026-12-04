from app.extensions import db
from app.models.user import AccountStatus, User, UserRole


def test_seed_demo_users_creates_approved_logins_and_is_idempotent(app, monkeypatch):
    app.config["ALLOW_DEMO_SEEDING"] = True
    monkeypatch.setenv("DEMO_SEED_PASSWORD", "DemoPassword123!")
    runner = app.test_cli_runner()

    result = runner.invoke(args=["seed-demo-users"])

    assert result.exit_code == 0
    assert "Created 2 demo account(s)" in result.output

    with app.app_context():
        customer = db.session.scalar(
            db.select(User).where(User.email == "demo.customer@example.test")
        )
        owner = db.session.scalar(
            db.select(User).where(User.email == "demo.owner@example.test")
        )
        assert customer is not None
        assert customer.role == UserRole.CUSTOMER.value
        assert customer.account_status == AccountStatus.APPROVED.value
        assert customer.check_password("DemoPassword123!")
        assert owner is not None
        assert owner.role == UserRole.OWNER.value
        assert owner.account_status == AccountStatus.APPROVED.value
        assert owner.store_name == "BuildCompare Demo Hardware"
        assert owner.check_password("DemoPassword123!")
        customer.set_password("PreserveThis123!")
        db.session.commit()

    second_result = runner.invoke(args=["seed-demo-users"])
    assert second_result.exit_code == 0
    assert "Created 0 demo account(s); left 2 existing account(s) unchanged." in (
        second_result.output
    )
    with app.app_context():
        customer = db.session.scalar(
            db.select(User).where(User.email == "demo.customer@example.test")
        )
        assert customer.check_password("PreserveThis123!")


def test_seed_demo_users_requires_explicit_opt_in(app, monkeypatch):
    monkeypatch.setenv("DEMO_SEED_PASSWORD", "DemoPassword123!")
    result = app.test_cli_runner().invoke(args=["seed-demo-users"])

    assert result.exit_code != 0
    assert "Demo seeding is disabled" in result.output
