import re
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import pytest

from app import create_app
from app.extensions import db


@pytest.fixture()
def app(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-key-with-enough-length-for-session-signing",
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "WTF_CSRF_ENABLED": True,
            "RATELIMIT_ENABLED": False,
            "ORDER_EVIDENCE_FOLDER": str(tmp_path / "order-evidence"),
        }
    )

    with app.app_context():
        db.create_all()

    yield app

    with app.app_context():
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def csrf_token_for():
    def get_csrf_token(client):
        response = client.get("/auth/login", follow_redirects=True)
        assert response.status_code == 200
        token = re.search(
            rb'name="csrf_token"[^>]*value="([^"]+)"',
            response.data,
        )
        assert token is not None
        return token.group(1).decode()

    return get_csrf_token