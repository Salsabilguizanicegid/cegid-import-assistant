"""Upload parser: reads CSV/TSV/Excel into a ParsedFile (headers + rows)."""

from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Optional

# pandas n'est utilisé QUE pour lire les fichiers Excel : import paresseux pour
# que l'application tourne (et traite les CSV/TSV) même sans pandas installé.


class ParserError(Exception):
    """Raised on any structural problem while reading an uploaded file."""


@dataclass
class ParsedFile:
    form_id: Optional[str]      # e.g. "#2069RCI-IV" (CSV line 1), may be None for Excel
    headers: list[str]
    rows: list[list[str]]
    source_format: str          # "csv" | "excel"
    encoding: Optional[str]     # detected encoding for CSV, None for Excel
    row_count: int

    def preview(self, n: int = 20) -> dict:
        return {
            "form_id": self.form_id,
            "source_format": self.source_format,
            "encoding": self.encoding,
            "headers": self.headers,
            "row_count": self.row_count,
            "rows": self.rows[:n],
            "truncated": self.row_count > n,
        }


_ENCODINGS = ("utf-8-sig", "utf-8", "cp1252", "latin-1")


def _decode(content: bytes) -> tuple[str, str]:
    """Return (text, encoding) trying a sensible ladder of encodings."""
    for enc in _ENCODINGS:
        try:
            return content.decode(enc), enc
        except UnicodeDecodeError:
            continue
    # last resort: never crash on a stray byte
    return content.decode("latin-1", errors="replace"), "latin-1"


def _sniff_delimiter(text: str) -> str:
    """
    Detect the CSV delimiter from the header row: Cegid files use ';' but the
    same file exported elsewhere may use ',' (or tab). Pick whichever splits the
    header into the most columns.
    """
    head = [l for l in text.splitlines() if l.strip()][:5]
    counts = {d: sum(l.count(d) for l in head) for d in (";", ",", "\t")}
    best = max(counts, key=counts.get)
    return best if counts[best] > 0 else ";"


def _parse_csv(content: bytes, delimiter: Optional[str] = None) -> ParsedFile:
    text, encoding = _decode(content)
    lines = text.splitlines()
    if not lines:
        raise ParserError("Empty file.")
    if delimiter is None:
        delimiter = _sniff_delimiter(text)

    # Cegid CSVs carry a "#form_id" marker on line 1; tolerate its absence.
    first = lines[0].split(delimiter)[0].strip()
    if first.startswith("#"):
        form_id = first
        if len(lines) < 2:
            raise ParserError("File has a form marker but no column header row.")
        header_line, data_lines = lines[1], lines[2:]
    else:
        form_id = None
        header_line, data_lines = lines[0], lines[1:]

    headers = [h.strip() for h in header_line.split(delimiter)]
    n = len(headers)
    rows = []
    for line in data_lines:
        if not line.strip():
            continue
        cells = line.split(delimiter)
        cells = cells[:n] + [""] * (n - len(cells))  # normalise width
        rows.append([c.strip() for c in cells])

    return ParsedFile(form_id, headers, rows, "csv", encoding, len(rows))


def _parse_excel(content: bytes, sheet: Optional[str] = None) -> ParsedFile:
    try:
        import pandas as pd
    except ImportError:
        raise ParserError("La lecture des fichiers Excel nécessite pandas "
                          "(pip install pandas). Les fichiers CSV/TSV fonctionnent sans.")
    xl = pd.ExcelFile(io.BytesIO(content))
    sheet_name = sheet or xl.sheet_names[0]
    df = xl.parse(sheet_name, header=0, dtype=str).fillna("")
    headers = [str(c).strip() for c in df.columns]
    rows = df.astype(str).values.tolist()
    rows = [[str(c).strip() for c in r] for r in rows]
    return ParsedFile(None, headers, rows, "excel", None, len(rows))


def parse_upload(filename: str, content: bytes, sheet: Optional[str] = None) -> ParsedFile:
    """Dispatch on the file extension; raise ParserError on failure."""
    name = (filename or "").lower()
    try:
        if name.endswith((".xlsx", ".xls", ".xlsm")):
            return _parse_excel(content, sheet=sheet)
        delimiter = "\t" if name.endswith(".tsv") else None  # None → auto-detect
        return _parse_csv(content, delimiter=delimiter)
    except ParserError:
        raise
    except Exception as e:
        raise ParserError(f"Could not read file {filename!r}: {e}") from e
