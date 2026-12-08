"""Comparación reproducible sin red: python -m scripts.benchmark_history lista.xml --country PAR."""
from __future__ import annotations

import argparse
import json
import time
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

from src.parser import parse_legacy_txt_path, parse_players_xml_path, parse_players_xml_stream


@contextmanager
def input_files(path: Path):
    """Acepta XML/TXT, un ZIP o el directorio cache/{period} (sin red)."""
    paths = sorted(path.glob("*.zip")) if path.is_dir() else [path]
    if not paths:
        raise ValueError("No hay archivos para medir")
    with tempfile.TemporaryDirectory() as tmp:
        extracted = []
        for i, item in enumerate(paths):
            if item.suffix != ".zip":
                extracted.append(item)
                continue
            with zipfile.ZipFile(item) as zf:
                member = next(n for n in zf.namelist() if n.lower().endswith((".xml", ".txt")))
                output = Path(tmp) / f"{i}{Path(member).suffix}"
                output.write_bytes(zf.read(member))
                extracted.append(output)
        yield extracted


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--country", default="PAR")
    parser.add_argument("--legacy", action="store_true")
    args = parser.parse_args()
    baseline = parse_legacy_txt_path if args.legacy else parse_players_xml_stream
    optimized = parse_legacy_txt_path if args.legacy else parse_players_xml_path
    country = args.country.upper()
    with input_files(args.path) as paths:
        start = time.perf_counter()
        old = [[p for p in baseline(path) if p["country"].strip().upper() == country] for path in paths]
        before = time.perf_counter() - start
        start = time.perf_counter()
        new = [list(optimized(path, country_codes=frozenset({country}))) for path in paths]
        after = time.perf_counter() - start
        assert old == new, "El parser optimizado cambió las filas"
        print(json.dumps({"file": str(args.path), "bytes": sum(path.stat().st_size for path in paths),
                          "files": len(paths), "players_per_file": [len(rows) for rows in new],
                          "before_sec": round(before, 3), "after_sec": round(after, 3),
                          "speedup": round(before / after, 2), "identical": True}))


if __name__ == "__main__":
    main()
