"""Importación de historial de ratings para Progress."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock
from collections.abc import Callable, Iterator
from datetime import date, datetime, timezone
from typing import Literal, Optional

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from src.config import get_settings
from src.database import get_db_session, get_engine, init_db
from src.downloader import (
    ListNotPublished,
    clean_history_cache,
    _valid_cached_zip,
    discover_period_archive_xml_zip_urls,
    extracted_txt_from_zip_url,
    extracted_xml_from_zip_url,
    get_current_xml_zip_urls,
    is_legacy_period,
    legacy_txt_zip_url,
)
from src.models import HistoryImportCheckpoint, Player, PlayerRatingHistory
from src.parser import parse_legacy_txt_path, parse_players_xml_path
from src.services.club_affiliates import load_affiliated_fideids

logger = logging.getLogger(__name__)

BATCH_SIZE = 5000

PeriodScope = Literal["rolling_months", "current_year", "since"]

# Las listas RPD/BLZ de FIDE usan el tag <rating> para su modalidad; se mapean a columnas distintas.
_HISTORY_KIND_ORDER: tuple[tuple[str, Callable[[dict], dict]], ...] = (
    (
        "standard",
        lambda p: {
            "fideid": p["fideid"],
            "rating": p.get("rating"),
            "rapid_rating": None,
            "blitz_rating": None,
            "games": p.get("games"),
            "rapid_games": None,
            "blitz_games": None,
        },
    ),
    (
        "rapid",
        lambda p: {
            "fideid": p["fideid"],
            "rating": None,
            "rapid_rating": p.get("rating"),
            "blitz_rating": None,
            "games": None,
            # Las listas por modalidad usan <games> (o <rapid_games> en la combinada).
            "rapid_games": p.get("rapid_games") if p.get("rapid_games") is not None else p.get("games"),
            "blitz_games": None,
        },
    ),
    (
        "blitz",
        lambda p: {
            "fideid": p["fideid"],
            "rating": None,
            "rapid_rating": None,
            "blitz_rating": p.get("rating"),
            "games": None,
            "rapid_games": None,
            "blitz_games": p.get("blitz_games") if p.get("blitz_games") is not None else p.get("games"),
        },
    ),
)


def _batch_upsert_history(session: Session, batch: list[dict], period: date) -> int:
    """Inserta o actualiza un batch en player_rating_history (upsert por fideid+period)."""
    if not batch:
        return 0

    tbl = PlayerRatingHistory.__table__
    stmt = pg_insert(PlayerRatingHistory).values(
        [
            {
                "fideid": p["fideid"],
                "period": period,
                "rating": p.get("rating"),
                "rapid_rating": p.get("rapid_rating"),
                "blitz_rating": p.get("blitz_rating"),
                "games": p.get("games"),
                "rapid_games": p.get("rapid_games"),
                "blitz_games": p.get("blitz_games"),
            }
            for p in batch
        ]
    )
    # Tres importaciones seguidas (STD / RPD / BLZ); NULL en EXCLUDED no debe borrar lo ya guardado.
    stmt = stmt.on_conflict_do_update(
        index_elements=["fideid", "period"],
        set_={
            "rating": func.coalesce(stmt.excluded.rating, tbl.c.rating),
            "rapid_rating": func.coalesce(stmt.excluded.rapid_rating, tbl.c.rapid_rating),
            "blitz_rating": func.coalesce(stmt.excluded.blitz_rating, tbl.c.blitz_rating),
            "games": func.coalesce(stmt.excluded.games, tbl.c.games),
            "rapid_games": func.coalesce(stmt.excluded.rapid_games, tbl.c.rapid_games),
            "blitz_games": func.coalesce(stmt.excluded.blitz_games, tbl.c.blitz_games),
        },
    )
    session.execute(stmt)
    return len(batch)


def _batched(iterator: Iterator[dict], size: int) -> Iterator[list[dict]]:
    """Agrupa un iterador en batches del tamaño indicado."""
    batch: list[dict] = []
    for item in iterator:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def _month_periods(months: int) -> list[date]:
    """Genera fechas (primer día del mes) para los últimos N meses."""
    today = date.today()
    periods: list[date] = []
    for i in range(months):
        # Primer día del mes hace i meses
        year = today.year
        month = today.month - i
        while month <= 0:
            month += 12
            year -= 1
        periods.append(date(year, month, 1))
    return periods


def _periods_since(since: date, today: Optional[date] = None) -> list[date]:
    """Primer día de cada mes desde ``since`` hasta el mes actual, del más nuevo al más viejo.

    Antes de 2012 FIDE no publicaba todos los meses: los que faltan se registran como vacíos en el
    checkpoint (ver :class:`ListNotPublished`) y con ``skip_completed`` no se vuelven a pedir.
    """
    today = today or date.today()
    d = date(today.year, today.month, 1)
    start = date(since.year, since.month, 1)
    out: list[date] = []
    while d >= start:
        out.append(d)
        d = date(d.year - 1, 12, 1) if d.month == 1 else date(d.year, d.month - 1, 1)
    return out


def _periods_current_year(today: Optional[date] = None) -> list[date]:
    """Primer día de cada mes desde enero del año en curso hasta el mes actual (inclusive)."""
    today = today or date.today()
    periods: list[date] = []
    d = date(today.year, 1, 1)
    end = date(today.year, today.month, 1)
    while d <= end:
        periods.append(d)
        if d.month == 12:
            d = date(d.year + 1, 1, 1)
        else:
            d = date(d.year, d.month + 1, 1)
    return periods


def _normalize_country_codes(codes: frozenset[str] | None) -> frozenset[str] | None:
    if not codes:
        return None
    out = frozenset(c.strip().upper() for c in codes if c and str(c).strip())
    return out or None


def _normalize_fide_ids(ids: frozenset[int] | None) -> frozenset[int] | None:
    if not ids:
        return None
    out = frozenset(int(i) for i in ids if i is not None)
    return out or None


def _fide_list_filter_key(fide_ids: frozenset[int]) -> str:
    """Clave estable para checkpoint (mismo conjunto → misma clave). ~70 chars."""
    canonical = ",".join(str(i) for i in sorted(fide_ids))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"fides:{digest}"


def _history_filter_key(codes: frozenset[str] | None, include_club_affiliates: bool) -> str:
    parts: list[str] = []
    if codes:
        parts.append(",".join(sorted(codes)))
    if include_club_affiliates:
        parts.append("club_affiliates")
    return "|".join(parts)


def _build_filter_key(
    codes: frozenset[str] | None,
    include_club_affiliates: bool,
    fide_ids: frozenset[int] | None,
) -> str:
    if fide_ids:
        return _fide_list_filter_key(fide_ids)
    return _history_filter_key(codes, include_club_affiliates)


def _completed_periods(session: Session, period_scope: str, filter_key: str) -> set[date]:
    stmt = select(HistoryImportCheckpoint.period).where(
        HistoryImportCheckpoint.country_filter == filter_key,
    )
    stmt = stmt.where(HistoryImportCheckpoint.period_scope != "daily_change_sync")
    if period_scope != "since":
        stmt = stmt.where(HistoryImportCheckpoint.period_scope == period_scope)
    # En modo "since" (backfill completo) un periodo ya importado por cualquier corrida cuenta: los
    # datos son los mismos, solo cambia cómo se pidió.
    return {row[0] for row in session.execute(stmt)}


def _upsert_checkpoint(
    session: Session,
    *,
    period: date,
    period_scope: str,
    filter_key: str,
    rows_parsed: int,
    rows_upserted: int,
) -> None:
    now = datetime.now(timezone.utc)
    tbl = HistoryImportCheckpoint.__table__
    stmt = pg_insert(tbl).values(
        period=period,
        country_filter=filter_key,
        period_scope=period_scope,
        rows_parsed=rows_parsed,
        rows_upserted=rows_upserted,
        finished_at=now,
    )
    stmt = stmt.on_conflict_do_update(
        constraint="uq_fide_history_import_checkpoint",
        set_={
            "rows_parsed": stmt.excluded.rows_parsed,
            "rows_upserted": stmt.excluded.rows_upserted,
            "finished_at": stmt.excluded.finished_at,
        },
    )
    session.execute(stmt)


def run_import_history(
    months: int = 24,
    *,
    period_scope: PeriodScope = "rolling_months",
    country_codes: frozenset[str] | None = None,
    include_club_affiliates: bool = False,
    skip_completed: bool = False,
    fide_ids: frozenset[int] | None = None,
    explicit_period: str | None = None,
    use_current_files: bool = False,
    since: date | None = None,
    no_cache: bool = False,
    cache_max_age_days: int | None = None,
    workers: int = 1,
    progress_callback: Callable[[dict], None] | None = None,
) -> dict:
    """
    Importa historial de ratings.

    Descarga el XML de cada periodo y guarda snapshots en player_rating_history.

    Args:
        months: En modo ``rolling_months``, meses hacia atrás desde hoy (primer día de cada mes).
        period_scope: ``rolling_months`` o ``current_year`` (solo meses del año calendario en curso).
        country_codes: Si se define (p. ej. ``frozenset({"PAR"})``), solo se persisten esas federaciones
            (código FIDE a mayúsculas). El XML completo se sigue parseando en streaming.
            Ignorado si ``fide_ids`` no está vacío.
        include_club_affiliates: Incluye también jugadores con club asignado en tabla local ``player``
            (filtro OR con ``country_codes``). Ignorado si ``fide_ids`` no está vacío.
        skip_completed: Si es True, omite periodos ya registrados en ``fide.history_import_checkpoint``.
        fide_ids: Si se define y no está vacío, solo se persisten estos FIDE ID (clave de checkpoint por hash
            estable del conjunto ordenado).
        explicit_period: Si se define (YYYY-MM-DD, primer día del mes), solo se importa ese período.
            Cuando se proporciona, ``months`` y ``period_scope`` se ignoran.
        use_current_files: Solo válido con ``explicit_period``. Si es True, descarga los tres ZIP actuales
            (standard_rating_list_xml.zip, rapid_rating_list_xml.zip, blitz_rating_list_xml.zip) y los
            persiste como el período indicado. Si es False, resuelve los ZIP históricos desde el archivo FIDE.

    Returns:
        dict con total_periods, total_records (upserts), total_rows_parsed, periods_imported,
        period_scope, country_codes, periods_skipped (opcional), fide_ids_mode, fide_id_count, filter_key,
        source (indica "current_files" o "archive").
    """
    if not 1 <= workers <= 3:
        raise ValueError("workers debe estar entre 1 y 3")
    if use_current_files and not explicit_period:
        raise ValueError("use_current_files requiere explicit_period")
    if explicit_period and since is not None:
        raise ValueError("explicit_period y since son excluyentes")
    fid = _normalize_fide_ids(fide_ids)
    codes = None if fid else _normalize_country_codes(country_codes)
    include_club = False if fid else include_club_affiliates
    filter_key = _build_filter_key(codes, include_club, fid)

    explicit_period_obj: date | None = None
    if explicit_period:
        from datetime import date as date_cls
        explicit_period_obj = date_cls.fromisoformat(explicit_period)
        if explicit_period_obj.day != 1:
            raise ValueError("explicit_period debe ser el primer día del mes")
        source: str = "current_files" if use_current_files else "archive"
        logger.info(
            "Importación explícita de periodo %s (source=%s)",
            explicit_period,
            source,
        )
    elif since is not None:
        periods = _periods_since(since)
        period_scope = "since"
        source = "archive"
        logger.info("Iniciando importación de historial desde %s (%d meses)", since, len(periods))
    elif period_scope == "current_year":
        periods = _periods_current_year()
        source = "archive"
        logger.info(
            "Iniciando importación de historial (año en curso: %d periodos, año %d)",
            len(periods),
            date.today().year,
        )
    else:
        periods = _month_periods(months)
        source = "archive"
        logger.info("Iniciando importación de historial (%d meses, rolling)", months)
    if fid:
        logger.info("Modo listado FIDE ID: %d identidades (filter_key=%s)", len(fid), filter_key)
    else:
        if codes:
            logger.info("Filtro federación: %s", ",".join(sorted(codes)))
        if include_club:
            logger.info("Filtro adicional habilitado: jugadores afiliados a club")

    if explicit_period_obj:
        periods_planned = [explicit_period_obj]
        working_scope = "explicit"
    else:
        periods_planned = list(periods)
        working_scope = period_scope

    engine = get_engine()
    init_db(engine)

    settings = get_settings()
    if not no_cache:
        clean_history_cache(cache_max_age_days)
    with get_db_session(engine=engine) as session:
        affiliated_fideids = load_affiliated_fideids(session) if include_club else frozenset()
        done = _completed_periods(session, working_scope, filter_key) if skip_completed else set()
    periods_skipped = [p.isoformat() for p in periods_planned if p in done]
    working = [p for p in periods_planned if p not in done]
    filters = {"country_codes": codes, "fide_ids": fid,
               "affiliated_fideids": affiliated_fideids if include_club else None}
    def report(event: str, **values):
        if progress_callback is not None:
            try:
                progress_callback({"event": event, **values})
            except Exception:
                logger.exception("No se pudo actualizar el progreso del importador")

    report("planned", total=len(periods_planned), skipped=len(periods_skipped))
    gate = Lock()
    next_start = 0.0

    def process_period(period: date) -> dict:
        nonlocal next_start
        with gate:
            delay = max(0, next_start - time.monotonic())
            if delay:
                time.sleep(delay)
            next_start = time.monotonic() + settings.fide_history_period_pause_sec
        period_str = period.isoformat()
        report("started", period=period_str)
        period_parsed = period_upserted = 0
        cache_dir = Path(settings.export_path) / "cache" / period_str
        legacy = not use_current_files and is_legacy_period(period_str)
        try:
            if use_current_files:
                zip_urls = get_current_xml_zip_urls()
            elif legacy:
                zip_urls = {"standard": legacy_txt_zip_url(period_str)}
            else:
                # Un mes completamente cacheado no necesita consultar a_download.php.
                cached = {}
                if not no_cache:
                    for kind, _ in _HISTORY_KIND_ORDER:
                        path = cache_dir / f"{kind}.zip"
                        try:
                            url = json.loads(path.with_suffix(".json").read_text())["url"]
                            if _valid_cached_zip(path, url):
                                cached[kind] = url
                        except (OSError, ValueError, KeyError):
                            pass
                zip_urls = cached if len(cached) == 3 else discover_period_archive_xml_zip_urls(period_str)
            # Cada mes posee una sesión: commit de filas + checkpoint o rollback de ambos.
            with get_db_session(engine=engine) as session:
                for kind, row_fn in _HISTORY_KIND_ORDER:
                    zip_url = zip_urls.get(kind)
                    if zip_url is None:
                        continue
                    opener = extracted_txt_from_zip_url if legacy else extracted_xml_from_zip_url
                    parse = parse_legacy_txt_path if legacy else parse_players_xml_path
                    # Las listas actuales cambian durante el mes: nunca reutilizar su caché histórica.
                    cache_path = None if no_cache or use_current_files else cache_dir / f"{kind}.zip"
                    with opener(zip_url, cache_path=cache_path) as xml_path:
                        for batch in _batched(parse(xml_path, **filters), BATCH_SIZE):
                            period_parsed += len(batch)
                            mapped = [row_fn(p) for p in batch]
                            _batch_upsert_history(session, mapped, period)
                            period_upserted += len(mapped)
                _upsert_checkpoint(
                    session, period=period, period_scope=working_scope, filter_key=filter_key,
                    rows_parsed=period_parsed, rows_upserted=period_upserted,
                )
            logger.info("Periodo %s confirmado: %d filas, %d upserts", period_str, period_parsed, period_upserted)
            return {"period": period_str, "rows_parsed": period_parsed, "rows_upserted": period_upserted}
        except ListNotPublished:
            try:
                if not legacy:
                    raise ValueError("ListNotPublished solo es válido para TXT legado")
                with get_db_session(engine=engine) as session:
                    _upsert_checkpoint(
                        session, period=period, period_scope=working_scope, filter_key=filter_key,
                        rows_parsed=0, rows_upserted=0,
                    )
            except Exception as exc:
                logger.exception("Error al confirmar periodo no publicado %s", period_str)
                return {"period": period_str, "error": str(exc)}
            logger.info("Periodo %s: lista TXT no publicada (404)", period_str)
            return {"period": period_str, "rows_parsed": 0, "rows_upserted": 0, "not_published": True}
        except Exception as exc:
            logger.exception("Error en periodo %s; mes revertido", period_str)
            return {"period": period_str, "error": str(exc)}
        finally:
            # En serie se espera después de terminar el mes; en paralelo el gate
            # limita también el comienzo de nuevas solicitudes al archivo.
            with gate:
                next_start = max(next_start, time.monotonic() + settings.fide_history_period_pause_sec)

    def import_period(period: date) -> dict:
        result = process_period(period)
        report("finished", period=period.isoformat(), failed="error" in result)
        return result

    try:
        if workers == 1:
            results = [import_period(period) for period in working]
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                results = list(pool.map(import_period, working))
    finally:
        engine.dispose()
    imported = [r for r in results if "error" not in r]
    failed = [r for r in results if "error" in r]
    return {
        "total_periods": len(working),
        "periods_requested": len(periods_planned),
        "total_records": sum(r["rows_upserted"] for r in imported),
        "total_rows_parsed": sum(r["rows_parsed"] for r in imported),
        "periods_imported": [r["period"] for r in imported],
        "periods_failed": failed,
        "periods_not_published": [r["period"] for r in imported if r.get("not_published")],
        "periods_skipped": periods_skipped,
        "period_scope": working_scope,
        "country_codes": sorted(codes) if codes else None,
        "include_club_affiliates": include_club,
        "fide_ids_mode": bool(fid),
        "fide_id_count": len(fid) if fid else None,
        "filter_key": filter_key,
        "source": source,
    }


# ---------------------------------------------------------------------------
# Sincronización diaria basada en cambios (no reemplaza el backfill mensual de arriba,
# que sigue siendo la fuente de snapshots densos para el selector de mes histórico).
# ---------------------------------------------------------------------------

_KIND_COLUMN: dict[str, str] = {"standard": "rating", "rapid": "rapid_rating", "blitz": "blitz_rating"}


def _batch_upsert_history_full(session: Session, batch: list[dict], period: date) -> int:
    """Inserta/actualiza filas de cambio ya completas (rating + rapid_rating + blitz_rating).

    A diferencia de `_batch_upsert_history` (pensada para las 3 pasadas STD/RPD/BLZ de un mismo
    período histórico, donde cada pasada trae una sola modalidad y el COALESCE evita que una
    pasada pise las otras dos), cada fila que llega acá ya representa el estado completo del
    jugador para hoy: si una modalidad pasó a NULL (dejó de figurar, p. ej. por inactividad),
    tiene que quedar NULL de verdad, no conservar el valor anterior.
    """
    if not batch:
        return 0
    stmt = pg_insert(PlayerRatingHistory).values(
        [
            {
                "fideid": p["fideid"],
                "period": period,
                "rating": p.get("rating"),
                "rapid_rating": p.get("rapid_rating"),
                "blitz_rating": p.get("blitz_rating"),
                "games": p.get("games"),
                "rapid_games": p.get("rapid_games"),
                "blitz_games": p.get("blitz_games"),
            }
            for p in batch
        ]
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["fideid", "period"],
        set_={
            "rating": stmt.excluded.rating,
            "rapid_rating": stmt.excluded.rapid_rating,
            "blitz_rating": stmt.excluded.blitz_rating,
            "games": stmt.excluded.games,
            "rapid_games": stmt.excluded.rapid_games,
            "blitz_games": stmt.excluded.blitz_games,
        },
    )
    session.execute(stmt)
    return len(batch)


def _load_tracked_fideids(session: Session) -> set[int]:
    """FIDE IDs con al menos una fila ya existente en player_rating_history.

    Sirve para detectar jugadores que desaparecen por completo de las tres listas actuales
    (no solo de una modalidad) y que por lo tanto necesitan una baja explícita.
    """
    rows = session.execute(text("SELECT DISTINCT fideid FROM fide.player_rating_history"))
    return {int(r[0]) for r in rows}


def _load_country_fideids(session: Session, country_codes: frozenset[str]) -> set[int]:
    """FIDE IDs locales que pertenecen a las federaciones incluidas por el filtro."""
    if not country_codes:
        return set()
    rows = session.execute(select(Player.fideid).where(func.upper(Player.country).in_(country_codes)))
    return {int(r[0]) for r in rows}


def _load_last_known_ratings(
    session: Session, fideids: set[int]
) -> dict[int, tuple[Optional[int], ...]]:
    """Último estado conocido (tres ratings + tres contadores de partidas) por fideid, sin importar el período."""
    if not fideids:
        return {}
    rows = session.execute(
        text(
            """
            SELECT DISTINCT ON (fideid) fideid, rating, rapid_rating, blitz_rating, games, rapid_games, blitz_games
            FROM fide.player_rating_history
            WHERE fideid = ANY(:ids)
            ORDER BY fideid, period DESC
            """
        ),
        {"ids": list(fideids)},
    )
    return {int(r[0]): tuple(r[1:]) for r in rows}


def run_daily_change_sync(
    *,
    country_codes: frozenset[str] | None = None,
    include_club_affiliates: bool = False,
    fide_ids: frozenset[int] | None = None,
    period: Optional[date] = None,
) -> dict:
    """
    Sincronización diaria basada en cambios.

    Descarga los tres ZIP *actuales* de FIDE (standard/rapid/blitz) y compara, jugador por
    jugador, el rating resultante contra el último valor conocido en `player_rating_history`.
    Solo se escribe una fila nueva (period = primer día del mes observado) cuando al menos una
    modalidad cambió respecto a lo último guardado —incluida la baja explícita a NULL cuando un
    jugador deja de figurar en una modalidad (inactividad) o en las tres (desaparece de FIDE)—,
    o cuando el jugador es nuevo. A diferencia de `run_import_history`, correr esto todos los
    días no genera una fila por jugador por día: el volumen queda acotado a cambios reales, sin
    importar cuántas veces se ejecute ni la cadencia real de publicación de FIDE.

    No reemplaza el backfill mensual (`period_scope=rolling_months|current_year` arriba): ese
    sigue siendo la fuente de snapshots densos mes a mes para el selector de mes histórico. Este
    job alimenta "vigente ahora" (gainers, nuevos rankeados, progreso) con datos frescos.

    Args:
        country_codes / include_club_affiliates / fide_ids: mismo significado que en
            `run_import_history`.
        period: fecha de observación; `period` se normaliza al primer día de ese mes.

    Returns:
        dict con period, rows_parsed, players_evaluated, rows_changed y metadata del filtro.
    """
    fid = _normalize_fide_ids(fide_ids)
    codes = None if fid else _normalize_country_codes(country_codes)
    include_club = False if fid else include_club_affiliates
    filter_key = _build_filter_key(codes, include_club, fid)
    observed_on = period or date.today()
    run_period = observed_on.replace(day=1)

    logger.info("Iniciando sincronización diaria (period=%s, filter_key=%s)", run_period, filter_key or "(sin filtro)")

    engine = get_engine()
    init_db(engine)

    values_by_kind: dict[str, dict[int, int]] = {"standard": {}, "rapid": {}, "blitz": {}}
    games_by_kind: dict[str, dict[int, int | None]] = {kind: {} for kind, _ in _HISTORY_KIND_ORDER}
    total_rows_parsed = 0

    with get_db_session(engine=engine) as session:
        affiliated_fideids: frozenset[int] = frozenset()
        if include_club and not fid:
            affiliated_fideids = load_affiliated_fideids(session)

        zip_urls = get_current_xml_zip_urls()
        for kind, row_fn in _HISTORY_KIND_ORDER:
            zip_url = zip_urls[kind]
            column = _KIND_COLUMN[kind]
            with extracted_xml_from_zip_url(zip_url) as xml_path:
                for p in parse_players_xml_path(
                    xml_path, country_codes=codes, fide_ids=fid,
                    affiliated_fideids=affiliated_fideids if include_club else None,
                ):
                    total_rows_parsed += 1
                    try:
                        fideid = int(p.get("fideid", 0))
                    except (TypeError, ValueError):
                        continue
                    if not fideid:
                        continue
                    if fid:
                        if fideid not in fid:
                            continue
                    elif codes or include_club:
                        matches = (codes and (p.get("country") or "").strip().upper() in codes) or (
                            include_club and fideid in affiliated_fideids
                        )
                        if not matches:
                            continue
                    mapped = row_fn(p)
                    value = mapped.get(column)
                    if value is not None:
                        values_by_kind[kind][fideid] = value
                        games_by_kind[kind][fideid] = mapped.get({"standard": "games", "rapid": "rapid_games", "blitz": "blitz_games"}[kind])
            logger.info("Pasada %s: %d jugadores relevantes con rating vigente", kind, len(values_by_kind[kind]))

        seen_today = set(values_by_kind["standard"]) | set(values_by_kind["rapid"]) | set(values_by_kind["blitz"])
        if fid:
            tracked = set(fid)
        else:
            tracked = _load_tracked_fideids(session)
            if codes or include_club:
                country_fideids = _load_country_fideids(session, codes) if codes else set()
                tracked &= country_fideids | set(affiliated_fideids)
        relevant_ids = tracked | seen_today
        last_known = _load_last_known_ratings(session, relevant_ids)

        changed: list[dict] = []
        for fideid in relevant_ids:
            new_std = values_by_kind["standard"].get(fideid)
            new_rpd = values_by_kind["rapid"].get(fideid)
            new_blz = values_by_kind["blitz"].get(fideid)
            games = tuple(games_by_kind[kind].get(fideid) for kind, _ in _HISTORY_KIND_ORDER)
            prev = last_known.get(fideid, (None,) * 6)
            if (new_std, new_rpd, new_blz, *games) == prev:
                continue
            changed.append(
                {"fideid": fideid, "rating": new_std, "rapid_rating": new_rpd, "blitz_rating": new_blz,
                 "games": games[0], "rapid_games": games[1], "blitz_games": games[2]}
            )

        rows_upserted = 0
        for batch in _batched(iter(changed), BATCH_SIZE):
            rows_upserted += _batch_upsert_history_full(session, batch, run_period)

        _upsert_checkpoint(
            session,
            period=run_period,
            period_scope="daily_change_sync",
            filter_key=filter_key,
            rows_parsed=total_rows_parsed,
            rows_upserted=rows_upserted,
        )

    logger.info(
        "Sincronización diaria %s: %d filas XML parseadas, %d jugadores evaluados, %d cambios reales persistidos",
        run_period.isoformat(),
        total_rows_parsed,
        len(relevant_ids),
        rows_upserted,
    )

    return {
        "period": run_period.strftime("%Y-%m-%d"),
        "rows_parsed": total_rows_parsed,
        "players_evaluated": len(relevant_ids),
        "rows_changed": rows_upserted,
        "country_codes": sorted(codes) if codes else None,
        "include_club_affiliates": include_club,
        "fide_ids_mode": bool(fid),
        "fide_id_count": len(fid) if fid else None,
        "filter_key": filter_key,
    }
