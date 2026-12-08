"""Inspección local del historial y su caché; no realiza peticiones a FIDE."""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from src.config import get_settings
from src.models import HistoryImportCheckpoint
from src.importer_history import _history_filter_key

KINDS = ("standard", "rapid", "blitz")


def parse_month(value: str) -> date:
    if not re.fullmatch(r"\d{4}-\d{2}", value):
        raise ValueError("Usar YYYY-MM")
    month = date.fromisoformat(value + "-01")
    if not date(2000, 1, 1) <= month <= date.today().replace(day=1):
        raise ValueError("El mes debe estar entre 2000-01 y el mes actual")
    return month


def cache_root() -> Path:
    return Path(get_settings().export_path) / "cache"


def list_cache() -> list[dict]:
    months = []
    root = cache_root()
    if not root.exists():
        return months
    for directory in sorted(root.iterdir(), reverse=True):
        if directory.is_symlink() or not directory.is_dir():
            continue
        try:
            period = date.fromisoformat(directory.name)
        except ValueError:
            continue
        if period.day != 1 or directory.name != period.isoformat():
            continue
        files = []
        for kind in KINDS:
            file = directory / f"{kind}.zip"
            try:
                if file.is_symlink() or not file.is_file():
                    continue
                stat = file.stat()
            except FileNotFoundError:  # Puede finalizar una limpieza concurrente.
                continue
            files.append({"kind": kind, "size_bytes": stat.st_size,
                          "downloaded_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()})
        if files:
            months.append({"period": period.isoformat(), "files": files,
                           "size_bytes": sum(f["size_bytes"] for f in files),
                           "downloaded_at": max(f["downloaded_at"] for f in files)})
    return months


def checkpoint_filter(country: str, include_club_affiliates: bool = False) -> str:
    return _history_filter_key(frozenset({country}), include_club_affiliates)


def checkpoint_query(country: str, since: date, include_club_affiliates: bool = False):
    return (
        HistoryImportCheckpoint.country_filter == checkpoint_filter(country, include_club_affiliates),
        HistoryImportCheckpoint.period >= since,
        HistoryImportCheckpoint.period_scope != "daily_change_sync",
    )


def history_coverage(session: Session, country: str, since: date, include_club_affiliates: bool = False) -> dict:
    current = date.today().replace(day=1)
    next_month = date(current.year + 1, 1, 1) if current.month == 12 else date(current.year, current.month + 1, 1)
    # COUNT DISTINCT evita contar dos veces al jugador si aún hay observaciones diarias antiguas.
    stats = session.execute(text("""
        SELECT date_trunc('month', h.period)::date AS period,
               count(DISTINCT h.fideid) AS players,
               count(DISTINCT h.fideid) FILTER (WHERE h.games IS NOT NULL) AS with_games,
               count(DISTINCT h.fideid) FILTER (WHERE h.rapid_games IS NOT NULL) AS with_rapid_games,
               count(DISTINCT h.fideid) FILTER (WHERE h.blitz_games IS NOT NULL) AS with_blitz_games
        FROM fide.player_rating_history h JOIN fide.players p ON p.fideid = h.fideid
        WHERE upper(p.country) = :country AND h.period >= :since AND h.period < :until
        GROUP BY date_trunc('month', h.period)::date
    """), {"country": country, "since": since, "until": next_month}).mappings()
    by_month = {r["period"]: dict(r) for r in stats}
    checkpoints = session.query(HistoryImportCheckpoint).filter(*checkpoint_query(country, since, include_club_affiliates)).order_by(
        HistoryImportCheckpoint.finished_at.desc(), HistoryImportCheckpoint.id.desc()
    ).all()
    by_checkpoint = {}
    for checkpoint in checkpoints:
        by_checkpoint.setdefault(checkpoint.period, {
            "rows_upserted": checkpoint.rows_upserted, "rows_parsed": checkpoint.rows_parsed,
            "completed_at": checkpoint.finished_at.isoformat(), "period_scope": checkpoint.period_scope,
        })
    cached = {m["period"]: [f["kind"] for f in m["files"]] for m in list_cache()}
    rows = []
    month = since
    while month <= current:
        iso = month.isoformat()
        row = by_month.get(month, {"players": 0, "with_games": 0, "with_rapid_games": 0, "with_blitz_games": 0})
        rows.append({**row, "period": iso, "checkpoint": by_checkpoint.get(month), "cache": cached.get(iso, [])})
        month = date(month.year + 1, 1, 1) if month.month == 12 else date(month.year, month.month + 1, 1)
    not_day_one = session.scalar(text("SELECT count(*) FROM fide.player_rating_history WHERE EXTRACT(DAY FROM period) <> 1"))
    return {"country": country, "since": since.strftime("%Y-%m"),
            "include_club_affiliates": include_club_affiliates,
            "checkpoint_filter": checkpoint_filter(country, include_club_affiliates), "months": rows, "totals": {
        "months_without_rows": sum(r["players"] == 0 for r in rows),
        "months_without_checkpoint": sum(r["checkpoint"] is None for r in rows),
        "rows_not_day_one": not_day_one,
    }}
