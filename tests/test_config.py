import pytest

from config import _database_uri


def test_database_uri_normalizes_postgres_provider_urls(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgres://buildcompare:example@db.example.invalid/buildcompare",
    )
    monkeypatch.delenv("RENDER", raising=False)

    assert _database_uri() == (
        "postgresql+psycopg://buildcompare:example@db.example.invalid/buildcompare"
    )


def test_render_requires_postgresql_database(monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(
        RuntimeError,
        match="Render deployments must configure DATABASE_URL",
    ):
        _database_uri()


def test_render_accepts_postgresql_database(monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://buildcompare:example@db.example.invalid/buildcompare",
    )

    assert _database_uri() == (
        "postgresql+psycopg://buildcompare:example@db.example.invalid/buildcompare"
    )
