"""Historial completo: listas TXT anteriores a sep-2012, meses sin lista y backfill --since."""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from src.downloader import discover_period_archive_xml_zip_urls, is_legacy_period, legacy_txt_zip_url
from src.importer_history import _periods_since
from src.parser import parse_legacy_txt_line


@pytest.mark.parametrize(
    "line, expected",
    [
        # 2001: título en minúscula, sin nacimiento
        ("   1401815  Aagaard, Jacob                   m     DEN     2374   18       ",
         {"fideid": 1401815, "country": "DEN", "rating": 2374, "games": 18, "name": "Aagaard, Jacob"}),
        ("   3700224  Acevedo, Victor                        PAR     2117    0       ",
         {"fideid": 3700224, "country": "PAR", "rating": 2117, "games": 0, "name": "Acevedo, Victor"}),
        # 2005: nacimiento dd.mm.aa
        (" 3700569  Abdo, Luis                            PAR  2034    0  20.03.54       ",
         {"fideid": 3700569, "country": "PAR", "rating": 2034, "games": 0, "name": "Abdo, Luis"}),
        # 2010/2012: "TitlFed", año de nacimiento y flag
        (" 8605360  A La, Teng Hua                        CHN  1915    0  1993  wi",
         {"fideid": 8605360, "country": "CHN", "rating": 1915, "games": 0, "name": "A La, Teng Hua"}),
        ("10207538  Bachmann, Axel                   g    PAR  2601   11  1989  ",
         {"fideid": 10207538, "country": "PAR", "rating": 2601, "games": 11, "name": "Bachmann, Axel"}),
    ],
)
def test_parses_every_legacy_layout(line, expected):
    row = parse_legacy_txt_line(line)
    assert row == expected


@pytest.mark.parametrize(
    "line",
    [
        "ID number Name                              TitlFed  Jul12 GamesBorn  Flag",
        "---------  ---------- -----   ----",
        "25001647  Akkilesh, P                           IND     0    0  2000  ",  # sin rating
        "",
    ],
)
def test_skips_headers_and_unrated(line):
    assert parse_legacy_txt_line(line) is None


def test_legacy_urls_and_cutoff():
    assert legacy_txt_zip_url("2005-01-01") == "https://ratings.fide.com/download/jan05frl.zip"
    assert legacy_txt_zip_url("2012-08-01") == "https://ratings.fide.com/download/aug12frl.zip"
    assert is_legacy_period("2012-08-01")
    assert not is_legacy_period("2012-09-01")


def test_periods_since_goes_back_month_by_month():
    periods = _periods_since(date(2011, 11, 1), today=date(2012, 2, 17))
    assert periods == [date(2012, 2, 1), date(2012, 1, 1), date(2011, 12, 1), date(2011, 11, 1)]


def test_archive_without_rapid_blitz_keeps_standard():
    html = 'href="https://ratings.fide.com/download/standard_sep12frl_xml.zip"'
    with patch("src.downloader._fetch_archive_html", return_value=html):
        urls = discover_period_archive_xml_zip_urls("2012-09-01")
    assert urls == {"standard": "https://ratings.fide.com/download/standard_sep12frl_xml.zip"}


def test_archive_without_standard_fails():
    html = 'href="https://ratings.fide.com/download/rapid_sep12frl_xml.zip"'
    with patch("src.downloader._fetch_archive_html", return_value=html), \
         patch("src.downloader.ARCHIVE_RETRY_DELAYS", ()):
        with pytest.raises(ValueError):
            discover_period_archive_xml_zip_urls("2012-09-01")


def test_api_since_validation():
    from pydantic import ValidationError

    from src.api.admin_routes import ImportHistoryRequest

    assert ImportHistoryRequest(since="2001-01-01").since == "2001-01-01"
    with pytest.raises(ValidationError):
        ImportHistoryRequest(since="2001-01-15")
    with pytest.raises(ValidationError):
        ImportHistoryRequest(since="1990-01-01")
    with pytest.raises(ValidationError):
        ImportHistoryRequest(since="2001-01-01", period="2024-01-01")


@pytest.mark.parametrize("failures", [2, 4])
def test_archive_empty_responses_retry_and_never_become_not_published(monkeypatch, http_server, failures):
    import src.downloader as downloader
    calls = []

    def respond(handler):
        calls.append(handler.path)
        html = b"<html>No links</html>" if len(calls) <= failures else b'https://ratings.fide.com/download/standard_sep12frl_xml.zip'
        handler.send_response(200)
        handler.end_headers()
        handler.wfile.write(html)

    monkeypatch.setattr(downloader, "ARCHIVE_RETRY_DELAYS", (0, 0, 0))
    with http_server(respond) as url:
        monkeypatch.setattr(downloader, "FIDE_ARCHIVE_DOWNLOAD_PAGE", url)
        if failures == 2:
            assert "standard" in downloader.discover_period_archive_xml_zip_urls("2012-09-01")
            assert len(calls) == 3
        else:
            with pytest.raises(downloader.ArchiveUnavailable):
                downloader.discover_period_archive_xml_zip_urls("2012-09-01")
            assert len(calls) == 4


def test_legacy_html_is_error_but_404_is_not_published(http_server):
    from src.downloader import extracted_txt_from_zip_url, ListNotPublished
    import zipfile

    def respond(handler):
        handler.send_response(404 if handler.path == "/missing" else 200)
        handler.end_headers()
        handler.wfile.write(b"<html>Request limited</html>")

    with http_server(respond) as url:
        with pytest.raises(zipfile.BadZipFile), extracted_txt_from_zip_url(url):
            pass
        with pytest.raises(ListNotPublished), extracted_txt_from_zip_url(url + "/missing"):
            pass


@pytest.mark.parametrize("mode", ["country", "affiliates", "ids", "empty_affiliates"])
@pytest.mark.parametrize("header", [
    "ID number Name                              TitlFed  Jan05 GamesBorn  Flag",
    "ID_NUMBER NAME                         TITLE COUNTRY JAN05 GAMES BIRTHDAY   FLAG",
])
def test_legacy_prefilter_matches_original_rows(tmp_path, mode, header):
    from src.parser import parse_legacy_txt_path, _matches_filter
    path = tmp_path / "jan05.txt"
    path.write_text(
        header + "\n"
        " 3700569  Abdo, Luis                            PAR  2034    0  20.03.54\n"
        " 8605360  A La, Teng Hua                        CHN  1915    8  1993  wi\n"
        "10207538  Bachmann, Axel                   g    PAR  2601   11  1989\n",
        encoding="latin-1",
    )
    options = {
        "country": {"country_codes": frozenset({"PAR"})},
        "affiliates": {"country_codes": frozenset({"PAR"}), "affiliated_fideids": frozenset({8605360})},
        "ids": {"country_codes": frozenset({"PAR"}), "fide_ids": frozenset({8605360})},
        "empty_affiliates": {"affiliated_fideids": frozenset()},
    }[mode]
    original = [row for row in parse_legacy_txt_path(path) if _matches_filter(
        row["fideid"], row["country"], options.get("country_codes"), options.get("fide_ids"), options.get("affiliated_fideids"))]
    assert list(parse_legacy_txt_path(path, **options)) == original
    assert len(original) == {"country": 2, "affiliates": 3, "ids": 1, "empty_affiliates": 0}[mode]


def test_truncated_filtered_xml_is_an_error(tmp_path):
    from src.parser import parse_players_xml_path
    from xml.etree.ElementTree import ParseError
    path = tmp_path / "truncated.xml"
    path.write_text("<playerslist><player><fideid>1</fideid><country>PAR</country></player>")
    with pytest.raises(ParseError):
        list(parse_players_xml_path(path, country_codes=frozenset({"PAR"})))
