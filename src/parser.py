"""Parseo del XML de jugadores FIDE (streaming con iterparse)."""

from __future__ import annotations

import io
import mmap
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO


def _local_tag(tag: str) -> str:
    return tag.split("}")[-1] if "}" in tag else tag


def _parse_int(value: str | None) -> int | None:
    """Convierte string a int, retorna None si vacío o inválido."""
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    try:
        return int(str(value).strip())
    except ValueError:
        return None


def _get_text(element: ET.Element, tag: str) -> str | None:
    """Obtiene el texto de un subelemento, retorna None si no existe."""
    child = element.find(tag)
    if child is None:
        for c in element:
            local_tag = _local_tag(c.tag)
            if local_tag == tag:
                return c.text.strip() if c.text else None
        return None
    return child.text.strip() if child.text else None


def _first_text(element: ET.Element, *tags: str) -> str | None:
    """Primer subelemento no vacío entre varios nombres (leyendas FIDE distintas por tipo de lista)."""
    for tag in tags:
        v = _get_text(element, tag)
        if v is not None and str(v).strip() != "":
            return v
    return None


def _parse_player_element(elem: ET.Element) -> dict | None:
    """Extrae los datos de un elemento player."""
    fideid = _parse_int(_get_text(elem, "fideid"))
    if fideid is None:
        return None

    return {
        "fideid": fideid,
        "name": _get_text(elem, "name") or "",
        "country": _get_text(elem, "country") or "",
        "sex": _get_text(elem, "sex"),
        "title": _get_text(elem, "title") or _get_text(elem, "titl"),
        "rating": _parse_int(_first_text(elem, "rating", "srtng")),
        "games": _parse_int(_first_text(elem, "games", "sgm")),
        "rapid_rating": _parse_int(_first_text(elem, "rapid_rating", "rrtng")),
        "rapid_games": _parse_int(_first_text(elem, "rapid_games", "rgm")),
        "blitz_rating": _parse_int(_first_text(elem, "blitz_rating", "brtng")),
        "blitz_games": _parse_int(_first_text(elem, "blitz_games", "bgm")),
        "k_std": _parse_int(_get_text(elem, "k")),
        "k_rpd": _parse_int(_get_text(elem, "rapid_k")),
        "k_blz": _parse_int(_get_text(elem, "blitz_k")),
        "birthday": _parse_int(_get_text(elem, "birthday")),
        "flag": _get_text(elem, "flag"),
        "foa_title": _get_text(elem, "foa_title"),
        "foa_rating": _parse_int(_get_text(elem, "foa_rating")),
    }


def parse_players_xml_stream(source: str | Path | BinaryIO) -> Iterator[dict]:
    """
    Parsea jugadores con iterparse (evento end en <player>) y libera memoria tras cada fila.

    `source` puede ser ruta a archivo XML, pathlib.Path, o objeto binario legible (p. ej. BytesIO).
    """
    # Solo procesar y limpiar en `end` de `<player>`: limpiar hijos antes rompe el árbol.
    for _event, elem in ET.iterparse(source, events=("end",)):
        if _local_tag(elem.tag) != "player":
            continue
        player = _parse_player_element(elem)
        if player:
            yield player
        elem.clear()


def parse_players_xml(xml_content: bytes) -> Iterator[dict]:
    """
    Parsea XML en memoria usando streaming (no carga el árbol completo).

    Para archivos grandes preferir parse_players_xml_stream sobre un path tras extraer el ZIP a disco.
    """
    return parse_players_xml_stream(io.BytesIO(xml_content))


def _matches_filter(fideid: int | None, country: str, country_codes, fide_ids, affiliated_fideids) -> bool:
    if fide_ids:
        return fideid in fide_ids
    if country_codes or affiliated_fideids is not None:
        return country.strip().upper() in (country_codes or ()) or fideid in (affiliated_fideids or ())
    return True


_PLAYER_BLOCK = re.compile(rb"<player(?=[\s>])[^>]*>.*?</player\s*>", re.DOTALL)
_COUNTRY = re.compile(rb"<country\s*>\s*([^<]*?)\s*</country\s*>")
_FIDEID = re.compile(rb"<fideid\s*>\s*(\d+)\s*</fideid\s*>")


def parse_players_xml_path(
    path: str | Path, *, country_codes: frozenset[str] | None = None,
    fide_ids: frozenset[int] | None = None, affiliated_fideids: frozenset[int] | None = None,
) -> Iterator[dict]:
    """Prefiltra bloques FIDE en bytes antes de construir árboles/dicts.

    mmap evita cargar todo el XML en el heap. Para XML con namespaces u otras
    variantes se conserva el parser general, con el mismo filtro de salida.
    """
    if not (country_codes or fide_ids or affiliated_fideids is not None):
        yield from parse_players_xml_stream(path)
        return
    with open(path, "rb") as source:
        head = source.read(4096)
        source.seek(0)
        if not head or b"xmlns" in head or b"<!DOCTYPE" in head:
            for row in parse_players_xml_stream(source):
                if _matches_filter(row["fideid"], row["country"], country_codes, fide_ids, affiliated_fideids):
                    yield row
            return
        with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as data:
            root = re.search(rb"<(?![!?])([A-Za-z_][\w.:-]*)[\s>]", head)
            if root is None or root[1] not in (b"players", b"players_list", b"playerslist"):
                for row in parse_players_xml_stream(source):
                    if _matches_filter(row["fideid"], row["country"], country_codes, fide_ids, affiliated_fideids):
                        yield row
                return
            if not re.search(rb"</" + root[1] + rb"\s*>\s*$", data[max(0, len(data) - 1024):]):
                raise ET.ParseError("XML sin cierre de lista")
            end = 0
            for match in _PLAYER_BLOCK.finditer(data):
                block = match.group()
                end = match.end()
                country = _COUNTRY.search(block)
                fid = _FIDEID.search(block)
                fideid = int(fid[1]) if fid else None
                if not _matches_filter(
                    fideid, country[1].decode("utf-8") if country else "",
                    country_codes, fide_ids, affiliated_fideids,
                ):
                    continue
                row = _parse_player_element(ET.fromstring(block))
                if row:
                    yield row
            if re.search(rb"<player(?=[\s>])", data[end:]):
                raise ET.ParseError("Bloque player XML incompleto")


# Listas FIDE anteriores a sep-2012: TXT de ancho fijo, solo estándar, con encabezados que cambian
# según el año ("ID_NUMBER NAME TITLE COUNTRY JAN05 GAMES ...", "ID number Name TitlFed Jan10 Games...").
# Se ancla en lo estable: ID al principio y "FED rating partidas" después del nombre (y título opcional).
_LEGACY_ROW = re.compile(
    r"^\s*(?P<id>\d{3,10})\s+(?P<name>\S.*?)\s{2,}(?:(?P<title>[A-Za-z]{1,3})\s+)?"
    r"(?P<fed>[A-Z]{3})\s+(?P<rating>\d{3,4})\s+(?P<games>\d{1,3})\b"
)


def parse_legacy_txt_line(
    line: str, *, country_codes: frozenset[str] | None = None,
    fide_ids: frozenset[int] | None = None, affiliated_fideids: frozenset[int] | None = None,
) -> dict | None:
    """Una línea de lista TXT antigua → dict con fideid, name, country, rating, games (o None si no es fila)."""
    m = _LEGACY_ROW.match(line)
    if not m:
        return None
    if not _matches_filter(int(m["id"]), m["fed"], country_codes, fide_ids, affiliated_fideids):
        return None
    return {
        "fideid": int(m.group("id")),
        "name": m.group("name").strip(),
        "country": m.group("fed"),
        "rating": int(m.group("rating")),
        "games": int(m.group("games")),
    }


def parse_legacy_txt_path(
    path: str | Path, *, country_codes: frozenset[str] | None = None,
    fide_ids: frozenset[int] | None = None, affiliated_fideids: frozenset[int] | None = None,
) -> Iterator[dict]:
    """Parsea una lista TXT antigua desde disco (latin-1: hay nombres con acentos de la época)."""
    fed_column = None
    with open(path, encoding="latin-1", errors="replace") as f:
        for line in f:
            # Los encabezados antiguos centran COUNTRY y no siempre señalan el
            # inicio de Fed. Calibrar el ancho con la primera fila válida.
            if fed_column is None:
                first = _LEGACY_ROW.match(line)
                if first:
                    fed_column = first.start("fed")
            if fed_column is not None and (country_codes or fide_ids or affiliated_fideids is not None):
                fed = line[fed_column:fed_column + 3]
                if len(fed) == 3 and fed.isascii() and fed.isalpha() and fed.isupper():
                    if not fide_ids and fed in (country_codes or ()):
                        pass
                    elif not fide_ids and not affiliated_fideids:
                        continue
                    else:
                        identity = re.match(r"^\s*(\d{3,10})\s", line)
                        if identity and not _matches_filter(
                            int(identity[1]), fed, country_codes, fide_ids, affiliated_fideids,
                        ):
                            continue
            row = parse_legacy_txt_line(
                line, country_codes=country_codes, fide_ids=fide_ids, affiliated_fideids=affiliated_fideids,
            )
            if row is not None:
                yield row
