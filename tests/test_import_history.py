"""Tests para /admin/import-history endpoint."""

from __future__ import annotations

from pathlib import Path
from datetime import date
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient


class TestImportHistoryValidation:
    """Validaciones de ImportHistoryRequest."""

    def test_period_must_be_first_day_of_month(self):
        """Rechazar fechas que no sean el primer día del mes."""
        from src.api.admin_routes import ImportHistoryRequest
        from pydantic import ValidationError

        with pytest.raises(ValidationError) as exc_info:
            ImportHistoryRequest(period="2026-07-15")

        errors = exc_info.value.errors()
        assert any("period" in str(e).lower() for e in errors)

    def test_period_july_1st_is_valid(self):
        """Período del primer día del mes es válido."""
        from src.api.admin_routes import ImportHistoryRequest

        req = ImportHistoryRequest(period="2026-07-01")
        assert req.period == "2026-07-01"

    def test_use_current_files_requires_period(self):
        """Rechazar use_current_files=true sin period."""
        from src.api.admin_routes import ImportHistoryRequest
        from pydantic import ValidationError

        with pytest.raises(ValidationError) as exc_info:
            ImportHistoryRequest(use_current_files=True)

        errors = exc_info.value.errors()
        assert any("use_current_files" in str(e).lower() or "period" in str(e).lower() for e in errors)

    def test_use_current_files_with_period_is_valid(self):
        """use_current_files=true con period es válido."""
        from src.api.admin_routes import ImportHistoryRequest

        req = ImportHistoryRequest(period="2026-07-01", use_current_files=True)
        assert req.period == "2026-07-01"
        assert req.use_current_files is True


class TestImportHistoryExplicitPeriod:
    """Tests para importación de período explícito."""

    def test_explicit_period_ignores_months_and_period_scope(self):
        """Cuando existe period, months y period_scope no deben afectar la selección."""
        from src.api.admin_routes import ImportHistoryRequest

        req = ImportHistoryRequest(
            period="2026-07-01",
            months=60,
            period_scope="current_year",
        )
        assert req.period == "2026-07-01"
        assert req.months == 60
        assert req.period_scope == "current_year"


class TestImportHistorySkipCompleted:
    """Tests para skip_completed."""

    def test_skip_completed_true_omits_period(self, mock_downloader):
        """skip_completed=true omite el período si ya fue importado."""
        with patch("src.importer_history.get_db_session") as mock_db, \
             patch("src.importer_history.get_engine") as mock_engine, \
             patch("src.importer_history.init_db"):

            mock_session = MagicMock()
            mock_engine.return_value = MagicMock()

            mock_db.return_value.__enter__ = MagicMock(return_value=mock_session)
            mock_db.return_value.__exit__ = MagicMock(return_value=None)

            mock_session.execute.return_value = [(date(2026, 7, 1),)]

            from src.importer_history import run_import_history

            result = run_import_history(
                explicit_period="2026-07-01",
                use_current_files=True,
                skip_completed=True,
                country_codes=frozenset({"PAR"}),
            )

            assert "2026-07-01" in result["periods_skipped"]
            assert result["total_periods"] == 0

    def test_skip_completed_false_reimports(self, mock_downloader):
        """skip_completed=false permite refrescar el snapshot."""
        with patch("src.importer_history.get_db_session") as mock_db, \
             patch("src.importer_history.get_engine") as mock_engine, \
             patch("src.importer_history.init_db"):

            mock_session = MagicMock()
            mock_engine.return_value = MagicMock()

            mock_db.return_value.__enter__ = MagicMock(return_value=mock_session)
            mock_db.return_value.__exit__ = MagicMock(return_value=None)

            mock_session.execute.return_value = []

            from src.importer_history import run_import_history

            result = run_import_history(
                explicit_period="2026-07-01",
                use_current_files=True,
                skip_completed=False,
                country_codes=frozenset({"PAR"}),
            )

            assert result["periods_requested"] == 1
            assert "2026-07-01" in result["periods_imported"]


class TestImportHistorySource:
    """Tests para el campo source en el resultado."""

    def test_source_archive_when_using_historical_files(self, mock_downloader):
        """source='archive' cuando se usan archivos históricos."""
        with patch("src.importer_history.get_db_session") as mock_db, \
             patch("src.importer_history.get_engine") as mock_engine, \
             patch("src.importer_history.init_db"):

            mock_session = MagicMock()
            mock_engine.return_value = MagicMock()

            mock_db.return_value.__enter__ = MagicMock(return_value=mock_session)
            mock_db.return_value.__exit__ = MagicMock(return_value=None)

            mock_session.execute.return_value = []

            from src.importer_history import run_import_history

            result = run_import_history(
                explicit_period="2026-06-01",
                use_current_files=False,
                skip_completed=False,
                country_codes=frozenset({"PAR"}),
            )

            assert result["source"] == "archive"

    def test_source_current_files_when_use_current_true(self, mock_downloader):
        """source='current_files' cuando use_current_files=True."""
        with patch("src.importer_history.get_db_session") as mock_db, \
             patch("src.importer_history.get_engine") as mock_engine, \
             patch("src.importer_history.init_db"):

            mock_session = MagicMock()
            mock_engine.return_value = MagicMock()

            mock_db.return_value.__enter__ = MagicMock(return_value=mock_session)
            mock_db.return_value.__exit__ = MagicMock(return_value=None)

            mock_session.execute.return_value = []

            from src.importer_history import run_import_history

            result = run_import_history(
                explicit_period="2026-07-01",
                use_current_files=True,
                skip_completed=False,
                country_codes=frozenset({"PAR"}),
            )

            assert result["source"] == "current_files"


class TestGetCurrentXmlZipUrls:
    """Tests para get_current_xml_zip_urls()."""

    def test_returns_all_three_urls(self):
        """Retorna standard, rapid y blitz."""
        from src.downloader import get_current_xml_zip_urls

        urls = get_current_xml_zip_urls()

        assert "standard" in urls
        assert "rapid" in urls
        assert "blitz" in urls
        assert urls["standard"] == "https://ratings.fide.com/download/standard_rating_list_xml.zip"
        assert urls["rapid"] == "https://ratings.fide.com/download/rapid_rating_list_xml.zip"
        assert urls["blitz"] == "https://ratings.fide.com/download/blitz_rating_list_xml.zip"


class TestTraditionalImport:
    """Tests para importación tradicional sin regressiones."""

    def test_rolling_months_default(self, mock_downloader):
        """Modo rolling_months por defecto."""
        with patch("src.importer_history.get_db_session") as mock_db, \
             patch("src.importer_history.get_engine") as mock_engine, \
             patch("src.importer_history.init_db"):

            mock_session = MagicMock()
            mock_engine.return_value = MagicMock()

            mock_db.return_value.__enter__ = MagicMock(return_value=mock_session)
            mock_db.return_value.__exit__ = MagicMock(return_value=None)

            mock_session.execute.return_value = []

            from src.importer_history import run_import_history

            result = run_import_history(
                months=2,
                period_scope="rolling_months",
                skip_completed=False,
                country_codes=frozenset({"PAR"}),
            )

            assert result["period_scope"] == "rolling_months"
            assert result["source"] == "archive"
            assert result["periods_requested"] == 2

    def test_current_year_scope(self, mock_downloader):
        """Modo current_year genera periodos de enero a mes actual."""
        with patch("src.importer_history.get_db_session") as mock_db, \
             patch("src.importer_history.get_engine") as mock_engine, \
             patch("src.importer_history.init_db"):

            mock_session = MagicMock()
            mock_engine.return_value = MagicMock()

            mock_db.return_value.__enter__ = MagicMock(return_value=mock_session)
            mock_db.return_value.__exit__ = MagicMock(return_value=None)

            mock_session.execute.return_value = []

            from datetime import date
            from unittest.mock import patch as mock_patch

            with mock_patch("src.importer_history.date") as mock_date:
                mock_date.today.return_value = date(2026, 6, 15)
                mock_date.side_effect = lambda *args, **kw: date(*args, **kw)

                from src.importer_history import run_import_history

                result = run_import_history(
                    months=12,
                    period_scope="current_year",
                    skip_completed=False,
                    country_codes=frozenset({"PAR"}),
                )

                assert result["period_scope"] == "current_year"
                assert result["source"] == "archive"


class TestDailyChangeSync:
    """Tests para run_daily_change_sync: solo debe persistir filas cuando algo cambió de verdad."""

    def test_new_player_is_written(self, mock_downloader):
        """Un fideid sin historial previo se escribe como cambio (alta nueva)."""
        with patch("src.importer_history.get_db_session") as mock_db, \
             patch("src.importer_history.get_engine") as mock_engine, \
             patch("src.importer_history.init_db"), \
             patch("src.importer_history._load_tracked_fideids", return_value=set()), \
             patch("src.importer_history._load_last_known_ratings", return_value={}), \
             patch("src.importer_history._batch_upsert_history_full") as mock_upsert, \
             patch("src.importer_history._upsert_checkpoint"):

            mock_session = MagicMock()
            mock_engine.return_value = MagicMock()
            mock_db.return_value.__enter__ = MagicMock(return_value=mock_session)
            mock_db.return_value.__exit__ = MagicMock(return_value=None)
            mock_upsert.side_effect = lambda session, batch, period: len(batch)

            from src.importer_history import run_daily_change_sync

            result = run_daily_change_sync(country_codes=frozenset({"PAR"}), period=date(2026, 8, 1))

            assert result["rows_changed"] == 1
            written = mock_upsert.call_args[0][1]
            # El fixture mock_downloader reusa el mismo XML (rating=2400) para los tres ZIP de
            # modalidad, y cada pasada lee el tag genérico <rating>; por eso std/rpd/blz dan 2400.
            assert written == [
                {"fideid": 123456, "rating": 2400, "rapid_rating": 2400, "blitz_rating": 2400, "games": 100, "rapid_games": 50, "blitz_games": 30}
            ]

    def test_unchanged_player_is_skipped(self, mock_downloader):
        """Si el último valor conocido es idéntico al de hoy, no se escribe ninguna fila."""
        with patch("src.importer_history.get_db_session") as mock_db, \
             patch("src.importer_history.get_engine") as mock_engine, \
             patch("src.importer_history.init_db"), \
             patch("src.importer_history._load_tracked_fideids", return_value={123456}), \
             patch(
                 "src.importer_history._load_last_known_ratings",
                 return_value={123456: (2400, 2400, 2400, 100, 50, 30)},
             ), \
             patch("src.importer_history._batch_upsert_history_full") as mock_upsert, \
             patch("src.importer_history._upsert_checkpoint"):

            mock_session = MagicMock()
            mock_engine.return_value = MagicMock()
            mock_db.return_value.__enter__ = MagicMock(return_value=mock_session)
            mock_db.return_value.__exit__ = MagicMock(return_value=None)

            from src.importer_history import run_daily_change_sync

            result = run_daily_change_sync(country_codes=frozenset({"PAR"}), period=date(2026, 8, 1))

            assert result["rows_changed"] == 0
            mock_upsert.assert_not_called()

    def test_player_missing_from_all_lists_gets_explicit_null_row(self, mock_downloader):
        """Un jugador ya trackeado que desaparece de las tres listas se registra en NULL (baja real),
        no se ignora ni conserva silenciosamente el último valor."""
        with patch("src.importer_history.get_db_session") as mock_db, \
             patch("src.importer_history.get_engine") as mock_engine, \
             patch("src.importer_history.init_db"), \
              patch(
                  "src.importer_history._load_tracked_fideids",
                  return_value={123456, 999999},
              ), \
              patch(
                  "src.importer_history._load_country_fideids",
                  return_value={123456, 999999},
              ), \
             patch(
                 "src.importer_history._load_last_known_ratings",
                 return_value={123456: (2400, 2400, 2400, 100, 50, 30), 999999: (1500, 1500, 1500, 0, 0, 0)},
             ), \
             patch("src.importer_history._batch_upsert_history_full") as mock_upsert, \
             patch("src.importer_history._upsert_checkpoint"):

            mock_session = MagicMock()
            mock_engine.return_value = MagicMock()
            mock_db.return_value.__enter__ = MagicMock(return_value=mock_session)
            mock_db.return_value.__exit__ = MagicMock(return_value=None)
            mock_upsert.side_effect = lambda session, batch, period: len(batch)

            from src.importer_history import run_daily_change_sync

            result = run_daily_change_sync(country_codes=frozenset({"PAR"}), period=date(2026, 8, 1))

            assert result["rows_changed"] == 1
            written = mock_upsert.call_args[0][1]
            assert written == [
                {"fideid": 999999, "rating": None, "rapid_rating": None, "blitz_rating": None, "games": None, "rapid_games": None, "blitz_games": None}
            ]

    def test_filtered_sync_only_nulls_missing_tracked_players_inside_scope(self, mock_downloader):
        """PAR y afiliados son evaluables; un extranjero no afiliado no debe nulificarse."""
        par_fideid = 123456
        affiliated_foreign_fideid = 222222
        unrelated_foreign_fideid = 333333

        with patch("src.importer_history.get_db_session") as mock_db, \
             patch("src.importer_history.get_engine") as mock_engine, \
             patch("src.importer_history.init_db"), \
             patch(
                 "src.importer_history.load_affiliated_fideids",
                 return_value=frozenset({affiliated_foreign_fideid}),
             ), \
             patch(
                 "src.importer_history._load_tracked_fideids",
                 return_value={par_fideid, affiliated_foreign_fideid, unrelated_foreign_fideid},
             ), \
             patch(
                 "src.importer_history._load_country_fideids",
                 return_value={par_fideid},
             ), \
             patch(
                 "src.importer_history._load_last_known_ratings",
                 return_value={
                     par_fideid: (2400, 2400, 2400, 100, 50, 30),
                     affiliated_foreign_fideid: (2100, 2050, 2000, 0, 0, 0),
                     unrelated_foreign_fideid: (1900, 1850, 1800, 0, 0, 0),
                 },
             ) as mock_last_known, \
             patch("src.importer_history._batch_upsert_history_full") as mock_upsert, \
             patch("src.importer_history._upsert_checkpoint"):

            mock_session = MagicMock()
            mock_engine.return_value = MagicMock()
            mock_db.return_value.__enter__ = MagicMock(return_value=mock_session)
            mock_db.return_value.__exit__ = MagicMock(return_value=None)
            mock_upsert.side_effect = lambda session, batch, period: len(batch)

            from src.importer_history import run_daily_change_sync

            result = run_daily_change_sync(
                country_codes=frozenset({"PAR"}),
                include_club_affiliates=True,
                period=date(2026, 8, 1),
            )

            assert result["players_evaluated"] == 2
            assert result["rows_changed"] == 1
            mock_last_known.assert_called_once_with(
                mock_session, {par_fideid, affiliated_foreign_fideid}
            )
            assert mock_upsert.call_args[0][1] == [
                {
                    "fideid": affiliated_foreign_fideid,
                    "rating": None,
                    "rapid_rating": None,
                    "blitz_rating": None,
                    "games": None, "rapid_games": None, "blitz_games": None,
                }
            ]

    def test_period_defaults_to_today(self, mock_downloader):
        """Sin --period explícito, usa el primer día del mes actual."""
        with patch("src.importer_history.get_db_session") as mock_db, \
             patch("src.importer_history.get_engine") as mock_engine, \
             patch("src.importer_history.init_db"), \
             patch("src.importer_history._load_tracked_fideids", return_value=set()), \
             patch("src.importer_history._load_last_known_ratings", return_value={}), \
             patch("src.importer_history._batch_upsert_history_full", return_value=1), \
             patch("src.importer_history._upsert_checkpoint"):

            mock_session = MagicMock()
            mock_engine.return_value = MagicMock()
            mock_db.return_value.__enter__ = MagicMock(return_value=mock_session)
            mock_db.return_value.__exit__ = MagicMock(return_value=None)

            from src.importer_history import run_daily_change_sync

            result = run_daily_change_sync(country_codes=frozenset({"PAR"}))

            assert result["period"] == date.today().replace(day=1).strftime("%Y-%m-%d")


@pytest.mark.parametrize("scheme", ["postgresql://", "postgresql+psycopg2://", "sqlite:///"])
def test_database_url_normalization(scheme):
    from src.config import Settings
    from src.database import get_engine
    raw = scheme + ("user:password@localhost/db" if not scheme.startswith("sqlite") else ":memory:")
    expected = raw.replace("postgresql://", "postgresql+psycopg2://", 1)
    assert Settings(_env_file=None, database_url=raw).database_url == expected
    engine = get_engine(raw)
    assert engine.url.drivername == ("sqlite" if scheme.startswith("sqlite") else "postgresql+psycopg2")
    engine.dispose()


@pytest.mark.parametrize("send_headers", [False, True])
def test_download_total_deadline_interrupts_stalled_socket(tmp_path, monkeypatch, http_server, send_headers):
    from threading import Event
    import time
    from src.downloader import _stream_download_to_file
    from src.config import get_settings
    requested = []
    release = Event()

    def stalled(handler):
        requested.append(handler.path)
        if send_headers:
            handler.send_response(200)
            handler.send_header("Content-Length", "100")
            handler.end_headers()
            handler.wfile.flush()
        release.wait(5)

    monkeypatch.setenv("FIDE_DOWNLOAD_DEADLINE_SEC", "0.2")
    monkeypatch.setenv("FIDE_DOWNLOAD_IDLE_TIMEOUT_SEC", "5")
    monkeypatch.setenv("FIDE_DOWNLOAD_ATTEMPTS", "2")
    get_settings.cache_clear()
    monkeypatch.setattr("src.downloader.time.sleep", lambda _: None)
    dest = tmp_path / "partial.zip"
    try:
        with http_server(stalled) as url:
            start = time.monotonic()
            with pytest.raises(TimeoutError):
                _stream_download_to_file(url, dest)
            assert time.monotonic() - start < 2
            assert len(requested) == 2
            assert not dest.exists()
    finally:
        release.set()


def test_zip_cache_reused_and_truncation_redownloaded(tmp_path, http_server):
    import io
    import zipfile
    from src.downloader import extracted_xml_from_zip_url, clean_history_cache
    from src.config import get_settings
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("players.xml", "<players/>")
    body = buf.getvalue()
    requests = []

    def respond(handler):
        requests.append(handler.path)
        handler.send_response(200)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    cache = Path(get_settings().export_path) / "cache/2026-01-01/standard.zip"
    with http_server(respond) as url:
        for _ in range(2):
            with extracted_xml_from_zip_url(url, cache_path=cache) as xml:
                assert xml.read_text() == "<players/>"
        assert len(requests) == 1
        cache.write_bytes(body[:20])
        with extracted_xml_from_zip_url(url, cache_path=cache):
            pass
        assert len(requests) == 2
        with extracted_xml_from_zip_url(url):
            pass
        assert len(requests) == 3  # no-cache usa temporal
    import os
    import time
    for file in cache.parent.iterdir():
        os.utime(file, (time.time() - 40 * 86400,) * 2)
    assert clean_history_cache(30) == 2
    assert not cache.exists()


@pytest.fixture
def history_pg(monkeypatch):
    """Integración opt-in, exclusivamente contra la BD efímera history_test."""
    import os
    from sqlalchemy import text
    from sqlalchemy.engine import make_url
    from src.database import get_engine, init_db
    url = os.environ.get("TEST_HISTORY_DATABASE_URL")
    if not url:
        pytest.skip("Definir TEST_HISTORY_DATABASE_URL para integración PostgreSQL")
    assert make_url(url).database == "history_test", "Usar solo la base efímera history_test"
    engine = get_engine(url)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS fide CASCADE"))
    init_db(engine)
    monkeypatch.setattr("src.importer_history.get_engine", lambda: engine)
    yield engine
    engine.dispose()


def test_period_sql_failure_rolls_back_only_that_month_and_resumes(history_pg, mock_downloader, monkeypatch):
    from sqlalchemy import text
    import src.importer_history as history
    periods = [date(2026, m, 1) for m in (3, 2, 1)]
    monkeypatch.setattr(history, "_periods_since", lambda _: periods)
    original = history._batch_upsert_history

    def failing(session, batch, period):
        original(session, batch, period)
        if period.month == 2:
            session.execute(text("SELECT 1 / 0"))

    monkeypatch.setattr(history, "_batch_upsert_history", failing)
    result = history.run_import_history(since=periods[-1], country_codes=frozenset({"PAR"}))
    assert result["periods_imported"] == ["2026-03-01", "2026-01-01"]
    assert len(result["periods_failed"]) == 1
    with history_pg.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM fide.player_rating_history")) == 2
        assert conn.scalar(text("SELECT count(*) FROM fide.history_import_checkpoint")) == 2
    monkeypatch.setattr(history, "_batch_upsert_history", original)
    resumed = history.run_import_history(since=periods[-1], skip_completed=True, country_codes=frozenset({"PAR"}))
    assert resumed["periods_imported"] == ["2026-02-01"]
    assert len(resumed["periods_skipped"]) == 2
    with history_pg.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM fide.history_import_checkpoint")) == 3
        assert conn.execute(text("SELECT games, rapid_games, blitz_games FROM fide.player_rating_history LIMIT 1")).one() == (100, 50, 30)


def test_interrupted_backfill_preserves_committed_period(history_pg, mock_downloader, monkeypatch):
    from sqlalchemy import text
    import src.importer_history as history
    periods = [date(2026, m, 1) for m in (3, 2, 1)]
    monkeypatch.setattr(history, "_periods_since", lambda _: periods)
    original = history._batch_upsert_history

    def interrupted(session, batch, period):
        original(session, batch, period)
        if period.month == 2:
            raise KeyboardInterrupt()

    monkeypatch.setattr(history, "_batch_upsert_history", interrupted)
    with pytest.raises(KeyboardInterrupt):
        history.run_import_history(since=periods[-1])
    with history_pg.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM fide.history_import_checkpoint")) == 1
        assert conn.scalar(text("SELECT count(*) FROM fide.player_rating_history")) == 1
    monkeypatch.setattr(history, "_batch_upsert_history", original)
    resumed = history.run_import_history(since=periods[-1], skip_completed=True, workers=3)
    assert resumed["periods_skipped"] == ["2026-03-01"]
    assert len(resumed["periods_imported"]) == 2


def test_daily_uses_month_start_and_updates_games_even_without_rating_change(history_pg, mock_downloader):
    from sqlalchemy import text
    from src.importer_history import run_daily_change_sync
    with history_pg.begin() as conn:
        conn.execute(text("INSERT INTO fide.players (fideid, name, country) VALUES (123456, 'Test', 'PAR')"))
        conn.execute(text("INSERT INTO fide.player_rating_history (fideid, period, rating, rapid_rating, blitz_rating) VALUES (123456, '2026-08-01', 2400, 2400, 2400)"))
    result = run_daily_change_sync(country_codes=frozenset({"PAR"}), period=date(2026, 8, 30))
    assert result["period"] == "2026-08-01"
    assert result["rows_changed"] == 1
    with history_pg.connect() as conn:
        assert conn.execute(text("SELECT period, games, rapid_games, blitz_games FROM fide.player_rating_history")).one() == (date(2026, 8, 1), 100, 50, 30)
    assert run_daily_change_sync(country_codes=frozenset({"PAR"}), period=date(2026, 8, 31))["rows_changed"] == 0


def test_month_normalization_migration_preserves_latest_nulls_and_games(history_pg):
    from sqlalchemy import text
    migration = Path(__file__).resolve().parents[2] / "backend/src/main/resources/db/migration/V54__normalize_fide_history_month.sql"
    if not migration.exists():
        pytest.skip("La migración Flyway se verifica desde el monorepo chessync")
    with history_pg.begin() as conn:
        conn.execute(text("""INSERT INTO fide.player_rating_history (fideid, period, rating, rapid_rating, games) VALUES
            (1, '2026-08-01', 2000, 1900, 12), (1, '2026-08-11', 2100, 1950, NULL),
            (1, '2026-08-30', NULL, 1980, NULL), (2, '2026-08-02', 1800, NULL, 0)"""))
        conn.exec_driver_sql(migration.read_text())
    with history_pg.connect() as conn:
        assert conn.execute(text("SELECT fideid, period, rating, rapid_rating, games FROM fide.player_rating_history ORDER BY fideid")).all() == [
            (1, date(2026, 8, 1), None, 1980, 12), (2, date(2026, 8, 1), 1800, None, 0)]
        assert conn.scalar(text("SELECT count(*) FROM fide.player_rating_history_daily_archive")) == 4
    from sqlalchemy.exc import IntegrityError
    with pytest.raises(IntegrityError), history_pg.begin() as conn:
        conn.execute(text("INSERT INTO fide.player_rating_history (fideid, period) VALUES (3, '2026-08-02')"))


@pytest.mark.parametrize("namespace", ["", ' xmlns="urn:fide"'])
@pytest.mark.parametrize("mode", ["country", "affiliates", "ids", "empty_affiliates"])
def test_xml_prefilter_matches_original_players_ratings_and_games(tmp_path, namespace, mode):
    from src.parser import parse_players_xml_path, parse_players_xml_stream, _matches_filter
    path = tmp_path / "monthly.xml"
    path.write_text(f'''<?xml version="1.0"?><players{namespace}>
        <player><fideid>1</fideid><name>José &amp; Co</name><country> PAR </country><rating>2400</rating><games>0</games><rapid_games>11</rapid_games><blitz_games>7</blitz_games></player>
        <player><fideid>2</fideid><country>ARG</country><rating>2100</rating><games>12</games></player>
        <player><fideid>3</fideid><country>PAR</country><srtng>2200</srtng><sgm>9</sgm></player>
        </players>''')
    options = {
        "country": {"country_codes": frozenset({"PAR"})},
        "affiliates": {"country_codes": frozenset({"PAR"}), "affiliated_fideids": frozenset({2})},
        "ids": {"country_codes": frozenset({"PAR"}), "fide_ids": frozenset({2})},
        "empty_affiliates": {"affiliated_fideids": frozenset()},
    }[mode]
    original = [row for row in parse_players_xml_stream(path) if _matches_filter(
        row["fideid"], row["country"], options.get("country_codes"), options.get("fide_ids"), options.get("affiliated_fideids"))]
    assert list(parse_players_xml_path(path, **options)) == original
    assert len(original) == {"country": 2, "affiliates": 3, "ids": 1, "empty_affiliates": 0}[mode]


def test_failed_discovery_leaves_no_checkpoint(history_pg, monkeypatch, http_server):
    from sqlalchemy import text
    import src.downloader as downloader
    from src.importer_history import run_import_history

    def respond(handler):
        handler.send_response(200)
        handler.end_headers()
        handler.wfile.write(b"No links")

    monkeypatch.setattr(downloader, "ARCHIVE_RETRY_DELAYS", (0, 0, 0))
    with http_server(respond) as url:
        monkeypatch.setattr(downloader, "FIDE_ARCHIVE_DOWNLOAD_PAGE", url)
        result = run_import_history(explicit_period="2026-01-01")
    assert result["periods_imported"] == []
    assert len(result["periods_failed"]) == 1
    with history_pg.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM fide.history_import_checkpoint")) == 0


def test_checkpoint_failure_rolls_back_all_three_modalities(history_pg, mock_downloader, monkeypatch):
    from sqlalchemy import text
    import src.importer_history as history

    def fail_checkpoint(session, **kwargs):
        session.execute(text("SELECT 1 / 0"))

    monkeypatch.setattr(history, "_upsert_checkpoint", fail_checkpoint)
    result = history.run_import_history(explicit_period="2026-01-01")
    assert len(result["periods_failed"]) == 1
    assert result["total_records"] == 0
    with history_pg.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM fide.player_rating_history")) == 0
        assert conn.scalar(text("SELECT count(*) FROM fide.history_import_checkpoint")) == 0


def test_warm_month_avoids_discovery_and_all_downloads(history_pg, monkeypatch, http_server):
    import io
    import zipfile
    import src.importer_history as history
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as zf:
        zf.writestr("players.xml", "<playerslist><player><fideid>123456</fideid><country>PAR</country><rating>2400</rating><games>0</games></player></playerslist>")
    calls = []

    def respond(handler):
        calls.append(handler.path)
        handler.send_response(200)
        handler.end_headers()
        handler.wfile.write(body.getvalue())

    with http_server(respond) as url:
        monkeypatch.setattr(history, "discover_period_archive_xml_zip_urls", lambda _: {
            kind: url + "/" + kind for kind in ("standard", "rapid", "blitz")})
        first = history.run_import_history(explicit_period="2026-01-01", country_codes=frozenset({"PAR"}))
        assert first["total_records"] == 3
        assert len(calls) == 3
        with patch.object(history, "discover_period_archive_xml_zip_urls", side_effect=AssertionError("No debe consultar archivo")):
            warm = history.run_import_history(explicit_period="2026-01-01", country_codes=frozenset({"PAR"}))
        assert warm["total_records"] == 3
        assert warm["periods_failed"] == []
        assert len(calls) == 3


def test_cli_reports_failed_periods_with_nonzero_exit(monkeypatch):
    from scripts import run_import_history as cli
    monkeypatch.setattr("sys.argv", ["run_import_history", "--period", "2026-01-01"])
    monkeypatch.setattr(cli, "run_import_history", lambda **kwargs: {"periods_failed": [{"period": "2026-01-01", "error": "failed"}]})
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
