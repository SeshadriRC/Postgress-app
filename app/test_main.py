from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from main import app

client = TestClient(app)


def test_health_endpoint():
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_status_without_db_config(monkeypatch):
    monkeypatch.delenv("DB_HOST", raising=False)
    monkeypatch.delenv("DB_USER", raising=False)
    monkeypatch.delenv("DB_PASSWORD", raising=False)
    resp = client.get("/api/db/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["connected"] is False
    assert "Missing DB config" in data["message"]


def test_readyz_returns_503_when_db_not_configured(monkeypatch):
    monkeypatch.delenv("DB_HOST", raising=False)
    monkeypatch.setenv("READYZ_CHECK_DB", "true")
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["status"] == "not_ready"


def test_readyz_returns_200_when_db_reachable(monkeypatch):
    monkeypatch.setenv("READYZ_CHECK_DB", "true")
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_cur.fetchone.return_value = {"ok": 1}

    @contextmanager
    def fake_cursor():
        yield mock_conn, mock_cur

    with patch("main.db_cursor", fake_cursor):
        resp = client.get("/readyz")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ready"
        assert resp.json()["db_check"] == "ok"


def test_crud_notes_with_mocked_postgres(monkeypatch):
    monkeypatch.setenv("POD_NAME", "postgres-notes-app-test-pod")
    now = datetime(2026, 12, 8, 6, 0, tzinfo=timezone.utc)

    mock_conn = MagicMock()
    mock_cur = MagicMock()

    @contextmanager
    def fake_cursor():
        yield mock_conn, mock_cur

    sample_row = {
        "id": 1,
        "title": "K8s PVC Test",
        "content": "Data survives pod restart",
        "pod_name": "postgres-notes-app-test-pod",
        "created_at": now,
        "updated_at": now,
    }

    with patch("main.db_cursor", fake_cursor):
        mock_cur.fetchone.return_value = sample_row
        created = client.post(
            "/api/notes",
            json={"title": "K8s PVC Test", "content": "Data survives pod restart"},
        )
        assert created.status_code == 201
        assert created.json()["id"] == 1
        assert created.json()["pod_name"] == "postgres-notes-app-test-pod"
        mock_conn.commit.assert_called()

        mock_cur.fetchall.return_value = [sample_row]
        listed = client.get("/api/notes")
        assert listed.status_code == 200
        assert listed.json()["count"] == 1
        assert listed.json()["notes"][0]["title"] == "K8s PVC Test"

        updated_row = {**sample_row, "title": "Updated Title"}
        mock_cur.fetchone.return_value = updated_row
        updated = client.put(
            "/api/notes/1",
            json={"title": "Updated Title", "content": "Data survives pod restart"},
        )
        assert updated.status_code == 200
        assert updated.json()["title"] == "Updated Title"

        mock_cur.fetchone.return_value = {"id": 1}
        deleted = client.delete("/api/notes/1")
        assert deleted.status_code == 200
        assert deleted.json() == {"id": 1, "status": "deleted"}

        mock_cur.fetchone.return_value = None
        missing = client.delete("/api/notes/999")
        assert missing.status_code == 404
