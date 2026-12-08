"""Descarga de datos XML oficiales desde FIDE (streaming a disco)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx

from src.config import get_settings

logger = logging.getLogger(__name__)

CHUNK = 1024 * 1024

# Página de archivo oficial: enlaces por periodo (STD/RPD/BLZ en ZIPs distintos).
# `players_list_xml.zip?period=` devuelve el mismo listado actual; no sirve para historial.
FIDE_ARCHIVE_DOWNLOAD_PAGE = "https://ratings.fide.com/a_download.php"

CURRENT_STANDARD_URL = "https://ratings.fide.com/download/standard_rating_list_xml.zip"
CURRENT_RAPID_URL = "https://ratings.fide.com/download/rapid_rating_list_xml.zip"
CURRENT_BLITZ_URL = "https://ratings.fide.com/download/blitz_rating_list_xml.zip"


def discover_period_archive_xml_zip_urls(period: str) -> dict[str, str]:
    """
    Obtiene las URLs de los ZIP XML (standard / rapid / blitz) para un periodo de lista FIDE.

    Args:
        period: Fecha del primer día del mes, formato ``YYYY-MM-DD`` (ej. ``2024-05-01``).

    Returns:
        Diccionario con claves ``standard``, ``rapid``, ``blitz`` y URL completa a cada ZIP.
    """
    url = f"{FIDE_ARCHIVE_DOWNLOAD_PAGE}?period={period}"
    for attempt in range(len(ARCHIVE_RETRY_DELAYS) + 1):
        try:
            html = _fetch_archive_html(url)
            found: dict[str, str] = {}
            for match in re.finditer(
                r"https://ratings\.fide\.com/download/(standard|rapid|blitz)_\w+_xml\.zip",
                html, flags=re.IGNORECASE,
            ):
                found.setdefault(match.group(1).lower(), match.group(0))
            if "standard" not in found:
                raise ArchiveUnavailable(f"FIDE no devolvió enlaces para period={period}; posible límite de pedidos")
            return found
        except (ArchiveUnavailable, httpx.HTTPError, TimeoutError) as exc:
            if attempt == len(ARCHIVE_RETRY_DELAYS):
                raise ArchiveUnavailable(f"Archivo FIDE inaccesible para period={period}") from exc
            delay = ARCHIVE_RETRY_DELAYS[attempt]
            logger.warning("%s; reintento en %s s", exc, delay)
            time.sleep(delay)


def _fetch_archive_html(url: str) -> str:
    async def fetch() -> str:
        settings = get_settings()
        async with asyncio.timeout(settings.fide_download_deadline_sec):
            async with httpx.AsyncClient(timeout=settings.fide_download_idle_timeout_sec, follow_redirects=True) as client:
                response = await client.get(url)
                response.raise_for_status()
                return response.text
    return asyncio.run(fetch())


ARCHIVE_RETRY_DELAYS = (60, 180, 360)


class ArchiveUnavailable(ValueError):
    """Una respuesta vacía o fallida no demuestra que FIDE no publicó la lista."""


# Desde sep-2012 FIDE publica listas XML por modalidad en el archivo; antes solo hay TXT estándar
# de ancho fijo con nombre {mes}{aa}frl.zip (trimestral hasta 2008, bimestral 2009-2012).
LEGACY_LAST_PERIOD = "2012-08-01"
_MONTH_ABBR = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def is_legacy_period(period: str) -> bool:
    return period <= LEGACY_LAST_PERIOD


def legacy_txt_zip_url(period: str) -> str:
    """URL del TXT antiguo de un periodo ``YYYY-MM-01`` (ej. 2005-01-01 → jan05frl.zip)."""
    year, month = int(period[0:4]), int(period[5:7])
    return f"https://ratings.fide.com/download/{_MONTH_ABBR[month - 1]}{year % 100:02d}frl.zip"


class ListNotPublished(Exception):
    """FIDE no publicó lista ese mes (antes de 2012 no eran mensuales)."""


@contextmanager
def extracted_txt_from_zip_url(zip_url: str, *, cache_path: Path | None = None) -> Iterator[Path]:
    """Extrae el TXT legado; solo un 404 explícito significa lista no publicada."""
    with tempfile.TemporaryDirectory() as tmp:
        txt_path = Path(tmp) / "players.txt"
        try:
            with _zip_from_url(zip_url, cache_path) as zip_path:
                with zipfile.ZipFile(zip_path) as zf:
                    names = [n for n in zf.namelist() if n.lower().endswith(".txt")]
                    if not names:
                        raise ValueError(f"ZIP sin TXT: {zip_url}")
                    with zf.open(names[0]) as src, txt_path.open("wb") as dst:
                        shutil.copyfileobj(src, dst, length=CHUNK)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise ListNotPublished(zip_url) from exc
            raise
        yield txt_path


def get_current_xml_zip_urls() -> dict[str, str]:
    """
    Retorna las URLs de los tres ZIP XML actuales (standard / rapid / blitz).

    Estos archivos corresponden a la lista publicada más recientemente por FIDE,
    no a un periodo histórico específico.
    """
    return {
        "standard": CURRENT_STANDARD_URL,
        "rapid": CURRENT_RAPID_URL,
        "blitz": CURRENT_BLITZ_URL,
    }


def _build_url(period: str | None) -> str:
    settings = get_settings()
    url = settings.fide_xml_url
    if period:
        url = f"{url}?period={period}" if "?" not in url else f"{url}&period={period}"
    return url


async def _download_attempt(url: str, dest: Path) -> None:
    settings = get_settings()
    # La cancelación async interrumpe también una lectura SSL sin datos. Un chequeo
    # del reloj dentro de iter_bytes no puede hacerlo mientras el socket esté bloqueado.
    async with asyncio.timeout(settings.fide_download_deadline_sec):
        async with httpx.AsyncClient(timeout=settings.fide_download_idle_timeout_sec, follow_redirects=True) as client:
            async with client.stream("GET", url) as response:
                response.raise_for_status()
                received = 0
                with dest.open("wb") as out:
                    async for chunk in response.aiter_bytes(chunk_size=CHUNK):
                        out.write(chunk)
                        received += len(chunk)
                expected = response.headers.get("content-length")
                if expected and not response.headers.get("content-encoding") and received != int(expected):
                    raise ValueError(f"Descarga incompleta: {received}/{expected} bytes")
                if received == 0:
                    raise ValueError("Descarga vacía")


def _stream_download_to_file(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    settings = get_settings()
    for attempt in range(settings.fide_download_attempts):
        try:
            asyncio.run(_download_attempt(url, dest))
            logger.info("Descarga guardada: %s (%d bytes)", dest, dest.stat().st_size)
            return
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            dest.unlink(missing_ok=True)
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404:
                raise
            if attempt + 1 == settings.fide_download_attempts:
                raise
            logger.warning("Falló descarga %s (intento %d): %s", url, attempt + 1, exc)
            time.sleep(min(2 ** attempt, 10))
        except BaseException:
            dest.unlink(missing_ok=True)
            raise


def _valid_cached_zip(path: Path, url: str) -> bool:
    try:
        metadata = json.loads(path.with_suffix(".json").read_text())
        if metadata != {"url": url, "size": path.stat().st_size} or path.stat().st_size == 0:
            return False
        with zipfile.ZipFile(path) as zf:
            return bool(zf.infolist())
    except (OSError, ValueError, zipfile.BadZipFile):
        return False


@contextmanager
def _zip_from_url(url: str, cache_path: Path | None = None) -> Iterator[Path]:
    if cache_path is not None and _valid_cached_zip(cache_path, url):
        logger.info("Reutilizando ZIP: %s", cache_path)
        try:
            yield cache_path
        except zipfile.BadZipFile:
            cache_path.unlink(missing_ok=True)
            cache_path.with_suffix(".json").unlink(missing_ok=True)
            raise
        return
    directory = cache_path.parent if cache_path is not None else None
    if directory is not None:
        directory.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(suffix=".part", dir=directory)
    os.close(fd)
    partial = Path(name)
    try:
        _stream_download_to_file(url, partial)
        with zipfile.ZipFile(partial) as zf:
            if not zf.infolist():
                raise ValueError(f"ZIP vacío: {url}")
        if cache_path is not None:
            # Publicar solo archivos completos y metadatos coherentes, nunca un parcial.
            size = partial.stat().st_size
            metadata = partial.with_suffix(".json.part")
            try:
                metadata.write_text(json.dumps({"url": url, "size": size}))
                partial.replace(cache_path)
                metadata.replace(cache_path.with_suffix(".json"))
            finally:
                metadata.unlink(missing_ok=True)
            try:
                yield cache_path
            except zipfile.BadZipFile:
                cache_path.unlink(missing_ok=True)
                cache_path.with_suffix(".json").unlink(missing_ok=True)
                raise
        else:
            yield partial
    finally:
        partial.unlink(missing_ok=True)


def clean_history_cache(max_age_days: int | None = None) -> int:
    settings = get_settings()
    days = settings.fide_history_cache_max_age_days if max_age_days is None else max_age_days
    if days < 0:
        raise ValueError("cache_max_age_days debe ser >= 0")
    if days == 0:
        return 0
    cutoff = time.time() - days * 86400
    removed = 0
    for path in (Path(settings.export_path) / "cache").glob("*/*"):
        if path.is_file() and path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def _pick_xml_entry(xml_names: list[str]) -> str:
    """
    El ZIP combinado suele traer varios XML; evitar elegir al azar `*_foa.xml` si existe la lista principal.
    """
    if not xml_names:
        raise ValueError("Lista de XML vacía")
    lower = {n: n.lower() for n in xml_names}

    def is_foa(n: str) -> bool:
        return "_foa" in lower[n]

    non_foa = [n for n in xml_names if not is_foa(n)]
    pool = non_foa if non_foa else xml_names

    for suffix in ("players_list_xml.xml", "standard_rating_list.xml"):
        for n in pool:
            if lower[n].endswith(suffix):
                return n
    return sorted(pool)[0]


def _extract_first_xml_from_zip(zip_path: Path, xml_path: Path) -> str:
    with zipfile.ZipFile(zip_path, "r") as zf:
        xml_names = [n for n in zf.namelist() if n.endswith(".xml")]
        if not xml_names:
            raise ValueError("No se encontró archivo XML en el ZIP")
        member = _pick_xml_entry(xml_names)
        with zf.open(member) as src, open(xml_path, "wb") as dst:
            shutil.copyfileobj(src, dst, length=CHUNK)
        logger.info("XML extraído a disco: %s (entrada ZIP: %s)", xml_path, member)
        return member


@contextmanager
def extracted_xml_from_zip_url(zip_url: str, *, cache_path: Path | None = None) -> Iterator[Path]:
    """Descarga o reutiliza el ZIP y extrae su XML a un temporal."""
    with tempfile.TemporaryDirectory() as tmp:
        xml_path = Path(tmp) / "players.xml"
        with _zip_from_url(zip_url, cache_path) as zip_path:
            _extract_first_xml_from_zip(zip_path, xml_path)
        yield xml_path


@contextmanager
def extracted_xml_tempfile(period: str | None = None) -> Iterator[Path]:
    """
    Descarga el ZIP a un temporal, extrae el primer .xml a otro temporal y hace yield de la ruta XML.

    Al salir del contexto borra ambos archivos.
    """
    url = _build_url(period)
    logger.info("Descargando datos FIDE desde %s", url)

    fd_zip, zip_str = tempfile.mkstemp(suffix=".zip")
    os.close(fd_zip)
    zip_path = Path(zip_str)

    fd_xml, xml_str = tempfile.mkstemp(suffix=".xml")
    os.close(fd_xml)
    xml_path = Path(xml_str)

    try:
        _stream_download_to_file(url, zip_path)
        _extract_first_xml_from_zip(zip_path, xml_path)
        yield xml_path
    finally:
        for p in (xml_path, zip_path):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass


def download_fide_xml(period: str | None = None) -> bytes:
    """
    Descarga ZIP y retorna el XML en memoria (legado; listas grandes pueden usar mucha RAM).

    Preferí `extracted_xml_tempfile` + `parse_players_xml_path` en el importador.
    """
    with extracted_xml_tempfile(period=period) as xml_path:
        return xml_path.read_bytes()
