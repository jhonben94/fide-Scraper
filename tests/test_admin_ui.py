"""Panel estático, autenticación, inspección y operaciones locales (sin red externa)."""
from __future__ import annotations

import re
import asyncio
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from src.api import admin_routes as admin
from src.api.main import app
from src.config import get_settings
from src.database import get_db_session
from src.models import HistoryImportCheckpoint

KEY = "admin-test-key"
HEADERS = {"X-API-Key": KEY}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("FIDE_SCRAPER_API_KEY", KEY)
    monkeypatch.setenv("FIDE_SCRAPER_ADMIN_ALLOWLIST", "")
    get_settings.cache_clear()
    with admin._jobs_lock:
        admin._jobs.clear()
        monkeypatch.setattr(admin, "_active_job_id", None)
    client = TestClient(app)  # Sin lifespan: no acceder a una BD configurada por el usuario.
    yield client
    client.close()
    app.dependency_overrides.clear()
    with admin._jobs_lock:
        admin._jobs.clear()
    get_settings.cache_clear()


@pytest.fixture
def pg_client(client, history_pg):
    def session():
        with get_db_session(engine=history_pg) as db:
            yield db
    app.dependency_overrides[admin.admin_session] = session
    yield client


def job(identifier, created, status="success"):
    return {"job_id": identifier, "created_at": created, "type": "import-history", "status": status,
            "request": {"since": "2021-01-01", "countries": ["PAR"]}}


def test_admin_ui_is_public_static_and_has_security_headers(client):
    response = client.get("/admin-ui")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Content-Security-Policy"].startswith("default-src 'self'")
    assert KEY not in response.text
    assert "<html lang=\"es\">" in response.text
    assert "<script src=\"/admin-ui/assets/admin.js\" defer>" in response.text
    assert "localStorage" not in client.get("/admin-ui/assets/admin.js").text
    assert "innerHTML" not in client.get("/admin-ui/assets/admin.js").text
    assert "sessionStorage" in client.get("/admin-ui/assets/admin.js").text
    for path in ("admin.js", "admin.css"):
        asset = client.get("/admin-ui/assets/" + path)
        assert asset.status_code == 200
        assert asset.headers["X-Frame-Options"] == "DENY"
        assert asset.headers["Cache-Control"] == "no-store"


NEW_ENDPOINTS = [
    ("GET", "/admin/ping", None), ("GET", "/admin/jobs", None),
    ("GET", "/admin/history/coverage?country=PAR&since=2021-01", None),
    ("POST", "/admin/history/checkpoints/reset", {"country": "PAR", "since": "2021-01"}),
    ("GET", "/admin/cache", None), ("DELETE", "/admin/cache/2021-01-01", None),
]


@pytest.mark.parametrize("method,path,body", NEW_ENDPOINTS)
@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "incorrecta"}])
def test_all_new_endpoints_require_key_before_database(client, method, path, body, headers):
    with patch.object(admin, "get_engine", side_effect=AssertionError("No debe acceder a BD")):
        response = client.request(method, path, json=body, headers=headers)
    assert response.status_code == 401
    assert KEY not in response.text
    assert "incorrecta" not in response.text


@pytest.mark.parametrize("method,path,body", NEW_ENDPOINTS)
def test_all_new_endpoints_apply_allowlist(client, monkeypatch, method, path, body):
    monkeypatch.setenv("FIDE_SCRAPER_ADMIN_ALLOWLIST", "203.0.113.1/32")
    get_settings.cache_clear()
    response = client.request(method, path, json=body, headers={**HEADERS, "X-Forwarded-For": "198.51.100.5"})
    assert response.status_code == 403


def test_ping_uses_version_file_and_no_configured_key_is_401(client, monkeypatch):
    version = (Path(__file__).resolve().parents[1] / "VERSION").read_text().strip()
    assert client.get("/admin/ping", headers=HEADERS).json() == {"ok": True, "version": version}
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    monkeypatch.setenv("FIDE_SCRAPER_API_KEY", "")
    get_settings.cache_clear()
    assert client.get("/admin/ping", headers=HEADERS).status_code == 401


def test_both_key_guards_use_constant_time_comparison(client):
    from src.api.deps import verify_optional_api_key
    import hmac
    with patch("src.api.deps.hmac.compare_digest", wraps=hmac.compare_digest) as digest:
        assert client.get("/admin/ping", headers=HEADERS).status_code == 200
        asyncio.run(verify_optional_api_key(KEY))
        with pytest.raises(HTTPException):
            asyncio.run(verify_optional_api_key("incorrecta"))
    assert digest.call_count == 3
    assert all(isinstance(arg, bytes) for call in digest.call_args_list for arg in call.args)


def test_jobs_sort_limit_and_active_identifier(client, monkeypatch):
    admin._jobs.update({"old": job("old", "2021-01-01T00:00:00Z"), "new": job("new", "2026-01-01T00:00:00Z", "running"), "mid": job("mid", "2025-01-01T00:00:00Z")})
    monkeypatch.setattr(admin, "_active_job_id", "new")
    response = client.get("/admin/jobs?limit=2", headers=HEADERS)
    assert response.status_code == 200
    assert [item["job_id"] for item in response.json()["jobs"]] == ["new", "mid"]
    assert response.json()["active_job_id"] == "new"
    assert response.headers["Cache-Control"] == "no-store"
    assert client.get("/admin/jobs?limit=0", headers=HEADERS).status_code == 422
    assert client.get("/admin/jobs?limit=101", headers=HEADERS).status_code == 422


def test_history_job_preserves_since_workers_and_cache_and_reports_progress(client, monkeypatch):
    captured = {}
    def run(**kwargs):
        captured.update(kwargs)
        callback = kwargs["progress_callback"]
        callback({"event": "planned", "total": 2, "skipped": 1})
        callback({"event": "started", "period": "2026-01-01"})
        callback({"event": "finished", "period": "2026-01-01", "failed": True})
        return {"periods_failed": [{"period": "2026-01-01", "error": "test"}]}
    monkeypatch.setattr(admin, "run_import_history", run)
    response = client.post("/admin/import-history", headers=HEADERS, json={"since": "2021-01-01", "countries": ["PAR"], "workers": 3, "no_cache": True, "skip_completed": True})
    assert response.status_code == 202
    assert response.json()["request"]["since"] == "2021-01-01"
    assert captured["since"] == date(2021, 1, 1)
    assert captured["workers"] == 3 and captured["no_cache"] is True
    status = client.get("/admin/jobs/" + response.json()["job_id"], headers=HEADERS).json()
    assert status["status"] == "failed"
    assert status["progress"] == {"total": 2, "processed": 1, "completed": 0, "failed": 1, "skipped": 1, "active_periods": []}
    assert client.get("/admin/jobs", headers=HEADERS).json()["active_job_id"] is None
    assert client.post("/admin/import-history", headers=HEADERS, json={"workers": 4}).status_code == 422


def test_cache_inspection_delete_validation_and_active_job(client, tmp_path, monkeypatch):
    root = Path(get_settings().export_path) / "cache"
    month = root / "2021-01-01"
    month.mkdir(parents=True)
    (month / "standard.zip").write_bytes(b"zip-data")
    (month / "standard.json").write_text("{}")
    outside = tmp_path / "outside"; outside.mkdir()
    (root / "2021-02-01").symlink_to(outside, target_is_directory=True)
    data = client.get("/admin/cache", headers=HEADERS).json()
    assert [m["period"] for m in data["months"]] == ["2021-01-01"]
    assert data["size_bytes"] == 8
    assert data["months"][0]["files"][0]["kind"] == "standard"
    assert data["months"][0]["downloaded_at"]
    assert client.delete("/admin/cache/2021-01-02", headers=HEADERS).status_code == 422
    assert client.delete("/admin/cache/2021-02-01", headers=HEADERS).status_code == 400
    admin._jobs["active"] = job("active", "2026-01-01", "running")
    monkeypatch.setattr(admin, "_active_job_id", "active")
    assert client.delete("/admin/cache/2021-01-01", headers=HEADERS).status_code == 409
    assert month.exists()
    monkeypatch.setattr(admin, "_active_job_id", None)
    assert client.delete("/admin/cache/2021-01-01", headers=HEADERS).json()["deleted"] is True
    assert not month.exists() and outside.exists()
    assert client.delete("/admin/cache/2021-01-01", headers=HEADERS).status_code == 404


def seed_checkpoint(conn, country, period, scope="since", rows=2):
    conn.execute(text("INSERT INTO fide.history_import_checkpoint (period, country_filter, period_scope, rows_parsed, rows_upserted, finished_at) VALUES (:period,:country,:scope,:rows,:rows,:finished)"), {"period": period, "country": country, "scope": scope, "rows": rows, "finished": datetime.now(timezone.utc)})


def test_coverage_includes_empty_months_games_checkpoints_and_invalid_dates(pg_client, history_pg):
    with history_pg.begin() as conn:
        conn.execute(text("INSERT INTO fide.players (fideid,name,country) VALUES (1,'Uno','PAR'),(2,'Dos','PAR'),(3,'Tres','ARG')"))
        conn.execute(text("""INSERT INTO fide.player_rating_history (fideid,period,rating,games,rapid_games,blitz_games) VALUES
            (1,'2021-01-01',2000,0,NULL,4), (1,'2021-01-11',2010,NULL,NULL,NULL),
            (2,'2021-01-01',2100,9,3,NULL), (3,'2021-01-01',2200,11,5,6),
            (1,'2021-03-01',2020,NULL,NULL,NULL)"""))
        seed_checkpoint(conn, "PAR", "2021-01-01")
        seed_checkpoint(conn, "PAR", "2021-03-01", "daily_change_sync")
        seed_checkpoint(conn, "ARG", "2021-03-01")
    cache = Path(get_settings().export_path) / "cache/2021-01-01"; cache.mkdir(parents=True)
    (cache / "standard.zip").write_bytes(b"zip")
    response = pg_client.get("/admin/history/coverage?country=par&since=2021-01", headers=HEADERS)
    assert response.status_code == 200
    data = response.json(); jan, feb, mar = data["months"][:3]
    assert (jan["players"], jan["with_games"], jan["with_rapid_games"], jan["with_blitz_games"]) == (2, 2, 1, 1)
    assert jan["checkpoint"]["rows_upserted"] == 2
    assert jan["checkpoint"]["completed_at"]
    assert jan["cache"] == ["standard"]
    assert feb["players"] == 0 and feb["checkpoint"] is None
    assert mar["players"] == 1 and mar["checkpoint"] is None
    assert data["totals"]["rows_not_day_one"] == 1
    assert data["totals"]["months_without_rows"] == len(data["months"]) - 2
    assert data["totals"]["months_without_checkpoint"] == len(data["months"]) - 1
    assert data["months"][-1]["period"] == date.today().replace(day=1).isoformat()
    assert pg_client.get("/admin/history/coverage?country=PAR&since=invalid", headers=HEADERS).status_code == 422


def test_coverage_uses_the_club_affiliates_checkpoint_filter_when_asked(pg_client, history_pg):
    with history_pg.begin() as conn:
        conn.execute(text("INSERT INTO fide.players (fideid,name,country) VALUES (1,'Uno','PAR')"))
        conn.execute(text("INSERT INTO fide.player_rating_history (fideid,period,rating,games) VALUES (1,'2021-01-01',2000,3)"))
        seed_checkpoint(conn, "PAR|club_affiliates", "2021-01-01", rows=7)
        seed_checkpoint(conn, "PAR|club_affiliates", "2021-02-01", "daily_change_sync")
    plain = pg_client.get("/admin/history/coverage?country=PAR&since=2021-01", headers=HEADERS).json()
    assert plain["checkpoint_filter"] == "PAR" and plain["include_club_affiliates"] is False
    assert plain["months"][0]["checkpoint"] is None
    clubs = pg_client.get("/admin/history/coverage?country=PAR&since=2021-01&include_club_affiliates=true", headers=HEADERS).json()
    assert clubs["checkpoint_filter"] == "PAR|club_affiliates" and clubs["include_club_affiliates"] is True
    jan, feb = clubs["months"][:2]
    assert jan["checkpoint"]["rows_upserted"] == 7 and jan["players"] == 1
    assert feb["checkpoint"] is None
    assert clubs["totals"]["months_without_checkpoint"] == len(clubs["months"]) - 1


def test_checkpoint_reset_preview_confirmation_busy_and_filter_isolation(pg_client, history_pg, monkeypatch, caplog):
    with history_pg.begin() as conn:
        for country, period, scope in [("PAR", "2020-12-01", "since"), ("PAR", "2021-01-01", "since"),
                ("PAR", "2021-01-01", "current_year"), ("PAR", "2021-01-01", "daily_change_sync"),
                ("PAR|club_affiliates", "2021-01-01", "since"), ("ARG", "2021-01-01", "since")]:
            seed_checkpoint(conn, country, period, scope)
    body = {"country": "PAR", "since": "2021-01"}
    preview = pg_client.post("/admin/history/checkpoints/reset", headers=HEADERS, json=body).json()
    assert preview["dry_run"] is True and preview["count"] == 2
    with history_pg.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM fide.history_import_checkpoint")) == 6
    assert pg_client.post("/admin/history/checkpoints/reset", headers=HEADERS, json={**body, "dry_run": False, "confirm": "wrong"}).status_code == 400
    admin._jobs["active"] = job("active", "2026-01-01", "running")
    monkeypatch.setattr(admin, "_active_job_id", "active")
    assert pg_client.post("/admin/history/checkpoints/reset", headers=HEADERS, json=body).status_code == 409
    monkeypatch.setattr(admin, "_active_job_id", None)
    with caplog.at_level("INFO", logger="src.api.admin_routes"):
        deleted = pg_client.post("/admin/history/checkpoints/reset", headers={**HEADERS, "X-Forwarded-For": "127.0.0.1"}, json={**body, "dry_run": False, "confirm": "RESET PAR 2021-01"})
    assert deleted.status_code == 200 and deleted.json()["count"] == 2
    assert "ip=127.0.0.1" in caplog.text and "deleted=2" in caplog.text and KEY not in caplog.text
    with history_pg.connect() as conn:
        remaining = conn.execute(select(HistoryImportCheckpoint.country_filter, HistoryImportCheckpoint.period_scope)).all()
    assert len(remaining) == 4
    assert ("PAR", "daily_change_sync") in remaining
    assert ("PAR|club_affiliates", "since") in remaining
    club = pg_client.post("/admin/history/checkpoints/reset", headers=HEADERS, json={**body, "include_club_affiliates": True})
    assert club.json()["count"] == 1
