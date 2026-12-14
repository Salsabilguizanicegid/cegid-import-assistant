"""
core/database.py — simulated persistent "database" for Sociétés (F8b)
=====================================================================

A tiny, file-backed store that grows with each import. It plays the role the
real Cegid database will later play, and is deliberately isolated behind three
functions so the real endpoint can replace it without touching any pipeline
logic:

    records_for(type, keys)      → F8b-1  raw lookup by key (the replaceable part)
    compare(type, headers, rows) → F8b-2  new / changed / identical + field diffs
    commit(type, headers, rows)  → F8b-4  insert new, overwrite changed (no history)

The store is a JSON file per import type: data/db_<TYPE>.json, a dict keyed by
the entity key (SIRET, 14 digits) → the last known record {column: value}.
Deleting the file resets the database to empty (version 0).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


# --------------------------------------------------------------------- helpers
def _db_path(import_type: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", import_type)
    return _DATA_DIR / f"db_{safe}.json"


def load(import_type: str) -> dict:
    p = _db_path(import_type)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save(import_type: str, db: dict) -> None:
    _DATA_DIR.mkdir(parents=True, exist_ok=True)
    _db_path(import_type).write_text(
        json.dumps(db, ensure_ascii=False, indent=1), encoding="utf-8")


def _norm_key(value: str) -> str:
    """Entity key = SIRET reduced to its digits (so '529 123…' == '529123…')."""
    return re.sub(r"\D", "", str(value or ""))


def _key_col(imp) -> str:
    return getattr(imp, "db_key", None) or "SIRET*"


def _row_key(imp, headers, row) -> str:
    kc = _key_col(imp)
    if kc in headers:
        i = headers.index(kc)
        if i < len(row):
            return _norm_key(row[i])
    return ""


def _as_record(headers, row, key_col: str | None = None) -> dict:
    rec = {h: (str(row[j]).strip() if j < len(row) else "") for j, h in enumerate(headers)}
    if key_col and key_col in rec:
        rec[key_col] = _norm_key(rec[key_col])      # SIRET stored/compared digit-only
    return rec


# ------------------------------------------------------------------ F8b-1 lookup
def records_for(import_type: str, keys: list[str]) -> dict:
    """Raw database lookup: {key: stored record | None}. This is the single
    seam the real database endpoint plugs into — same input/output shape."""
    db = load(import_type)
    return {k: db.get(_norm_key(k)) for k in keys}


# ---------------------------------------------------------------- F8b-2 compare
# Columns ignored when deciding "changed" (none by default; kept for tuning).
_IGNORE_FIELDS: set[str] = set()


def compare(import_type: str, headers: list[str], rows: list[list[str]]) -> list[dict]:
    """Classify every row against the stored database:
       - new       : key absent from the database
       - changed   : key present but at least one field differs (diffs listed)
       - identical : key present and all fields match
       - invalid   : no usable key (should not happen post-validation)
    """
    from core.registry import registry
    imp = registry.get(import_type)
    db = load(import_type)
    res = []
    for i, row in enumerate(rows):
        key = _row_key(imp, headers, row)
        rec_new = _as_record(headers, row, _key_col(imp))
        stored = db.get(key)
        if not key:
            state, diffs = "invalid", []
        elif stored is None:
            state, diffs = "new", []
        else:
            diffs = []
            for h in headers:
                if h in _IGNORE_FIELDS:
                    continue
                old = str(stored.get(h, "")).strip()
                new = str(rec_new.get(h, "")).strip()
                if old != new:
                    diffs.append({"field": h, "old": old, "new": new})
            state = "identical" if not diffs else "changed"
        res.append({
            "row": i, "key": key, "state": state,
            "raison": rec_new.get("Raison sociale", ""),
            "code": rec_new.get("Code*", ""),
            "diffs": diffs,
        })
    return res


# ----------------------------------------------------------------- F8b-4 commit
def commit(import_type: str, headers: list[str], rows: list[list[str]]) -> dict:
    """Insert new entities, overwrite changed ones (no history). Each record is
    stamped with a creation time (kept) and a last-import time (refreshed).
    Returns a summary: how many added, how many updated, plus any warnings."""
    from core.registry import registry
    from datetime import datetime
    imp = registry.get(import_type)
    db = load(import_type)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    added = updated = 0
    warnings = []
    for row in rows:
        key = _row_key(imp, headers, row)
        if not key:
            warnings.append("Une ligne sans SIRET a été ignorée.")
            continue
        rec = _as_record(headers, row, _key_col(imp))
        if key in db:
            rec["_created_at"] = db[key].get("_created_at", now)   # keep first-seen date
            updated += 1
        else:
            rec["_created_at"] = now
            added += 1
        rec["_updated_at"] = now                                   # last import date/time
        db[key] = rec                                              # overwrite → no history
    save(import_type, db)
    return {"added": added, "updated": updated,
            "warnings": warnings, "db_size": len(db)}


def all_records(import_type: str) -> list[dict]:
    """Every stored entity, most recently imported first — for the table view."""
    db = load(import_type)
    out = []
    for key, rec in db.items():
        item = {"_key": key}
        item.update(rec)
        out.append(item)
    out.sort(key=lambda r: r.get("_updated_at", ""), reverse=True)
    return out


def reset(import_type: str) -> None:
    p = _db_path(import_type)
    if p.exists():
        p.unlink()
