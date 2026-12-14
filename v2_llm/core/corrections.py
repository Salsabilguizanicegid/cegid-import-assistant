"""
Correction engine (post-meeting design).

Two phases, to keep the chat fast:

1. AUTOMATIC — the assistant fixes everything unambiguous by itself and then
   tells the user what it did (no clicking). This covers: totals/empty rows
   removed; amounts normalised (« 1 000 € » → « 1000 »); over-long values
   truncated; compound street numbers reduced to the first number
   (« 14-16 » → « 14 »); and legal forms converted to their reference CODE by
   understanding the wording (« Association » → ASS, « Fondation reconnue
   d'utilité publique » → FDT), for Bénéficiaire AND Intermédiaire together.

2. MANUAL (choice only) — the genuinely ambiguous cases are left to the user:
   the *Type de voie* field (RUE / AVENUE / BOULEVARD / CARREFOUR …). The user
   picks a B/T/Q code or empties it, and the choice is applied to Bénéficiaire
   AND Intermédiaire at once.

Corrections are grouped by column ROLE (the name without the
"Bénéficiaire -"/"Intermédiaire -" prefix), so the two sides are always handled
together in a single action.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime

from rapidfuzz import fuzz, process

from .registry import ImportType, registry

_KIND_LABEL = {
    "number": "Nombre invalide",
    "format": "Montant à normaliser",
    "date": "Date invalide",
    "code": "Code non autorisé",
    "length": "Valeur trop longue",
    "required": "Champ obligatoire vide",
}

_DATE_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d.%m.%Y", "%d/%m/%y", "%m/%d/%Y")
_JUNK_RE = re.compile(r"^\s*(total|sous[- ]total|totaux|somme|sum)\b", re.I)
_COMPOUND_RE = re.compile(r"^\s*\d+(?:\s*[-/,;+]\s*|\s+(?:et|à)\s+|\s+)\d+.*$", re.I)


# ---------------------------------------------------------------- helpers ----

def _strip_accents(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s))
    return "".join(c for c in s if not unicodedata.combining(c))


def _first_word(s: str) -> str:
    m = re.findall(r"[a-z0-9]+", _strip_accents(s).lower())
    return m[0] if m else ""


def _role(name: str) -> str:
    n = name
    for p in ("Bénéficiaire - ", "Bénéficiaire  ", "Bénéficiaire ",
              "Intermédiaire - ", "Intermédiaire  ", "Intermédiaire "):
        if n.startswith(p):
            n = n[len(p):]
    return n.strip()


def _clean_number(v: str) -> str:
    s = str(v).replace(",", ".")
    s = re.sub(r"[^\d.\-]", "", s)
    if s.count(".") > 1:
        head, _, tail = s.partition(".")
        s = head + "." + tail.replace(".", "")
    return s


def _first_number(v: str) -> str:
    nums = re.findall(r"\d+", str(v))
    return nums[0] if nums else str(v)


def _is_compound_number(v: str) -> bool:
    return bool(_COMPOUND_RE.match(str(v))) and len(re.findall(r"\d+", str(v))) > 1


def _reformat_date(v: str):
    v = str(v).strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(v, fmt).strftime("%d/%m/%Y")
        except ValueError:
            continue
    return None


def detect_junk_rows(imp: ImportType, headers: list[str], rows: list[list[str]]) -> list[dict]:
    required = {c["name"] for c in imp.columns if c.get("required")}
    req_idx = [i for i, h in enumerate(headers) if h in required]
    out = []
    for ri, row in enumerate(rows):
        filled = [c for c in row if str(c).strip()]
        if not filled:
            out.append({"row": ri, "reason": "ligne vide", "preview": ""})
            continue
        has_kw = any(_JUNK_RE.match(str(c)) for c in row)
        req_missing = all(not str(row[i]).strip() for i in req_idx) if req_idx else False
        mostly_empty = len(filled) <= max(2, len(row) // 5)
        if has_kw and (req_missing or mostly_empty):
            out.append({"row": ri, "reason": "ligne de total",
                        "preview": " | ".join(str(c) for c in filled[:3])})
    return out


def best_code(value: str, ref_table: str, tables: dict):
    """Best reference code for a free-text legal-form label (context match)."""
    valid = tables.get(ref_table, {})
    if not valid:
        return None
    if value in valid:                       # already a code
        return value, valid[value], 100.0
    vfw = _first_word(value)
    best = None
    for code, label in valid.items():
        sim = fuzz.token_sort_ratio(str(value), str(label))
        same_first = 1 if (vfw and _first_word(label) == vfw) else 0
        key = (same_first, sim)
        if best is None or key > best[0]:
            best = (key, code, label, sim)
    return (best[1], best[2], round(best[3], 1)) if best else None


def code_candidates(value: str, ref_table: str, tables: dict, n: int = 6) -> list[dict]:
    valid = tables.get(ref_table, {})
    if not valid:
        return []
    if len(valid) <= n:
        return [{"code": c, "label": l, "score": 100.0} for c, l in valid.items()]
    vfw = _first_word(value)
    scored = []
    for code, label in valid.items():
        sim = fuzz.token_sort_ratio(str(value), str(label))
        same = 1 if (vfw and _first_word(label) == vfw) else 0
        if str(value).upper().startswith(str(code).upper()):
            same, sim = 1, max(sim, 95.0)
        scored.append((same, sim, code, label))
    scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
    return [{"code": c, "label": l, "score": round(s, 1)} for _, s, c, l in scored[:n]]


# ------------------------------------------------- classification of a group --

def naf_candidates(value: str, tables: dict, n: int = 6) -> list[dict]:
    """Suggest real NAF/APE codes for an invalid one, ranked by CODE proximity
    (not label): a typo like '6201A' surfaces '6201Z', '62.01Z' surfaces '6201Z'."""
    valid = tables.get("naf_ape", {})
    if not valid:
        return []
    norm = re.sub(r"[^0-9A-Za-z]", "", str(value)).upper()
    out, seen = [], set()
    if norm in valid:                                  # normalisation gives a real code
        out.append({"code": norm, "label": valid[norm], "score": 100.0}); seen.add(norm)

    def _pref(a, b):                                   # length of common leading chars
        k = 0
        for x, y in zip(a, b):
            if x != y:
                break
            k += 1
        return k

    scored = []
    for code in valid:
        if code in seen:
            continue
        scored.append((_pref(norm, code), fuzz.ratio(norm, code), code))
    scored.sort(key=lambda t: (-t[0], -t[1], t[2]))    # shared prefix first, then similarity
    for _pf, sc, code in scored:
        out.append({"code": code, "label": valid[code], "score": round(float(sc), 1)})
        if len(out) >= n:
            break
    return out[:n]


def _is_auto(role: str, kind: str) -> bool:
    """Automatic, except choices the assistant must not make for the user."""
    if kind == "code":
        return "Forme juridique" in role   # only legal forms auto-convert to a code
    if kind in ("required", "siret"):
        return False        # empty required field / invalid SIRET → user decides
    return True


# ---------------------------------------------------------------- planning ----

def _group_errors(imp, errors, skip_rows, include_warnings):
    cols_by_name = {c["name"]: c for c in imp.columns}
    skip = set(skip_rows or [])
    kept = [e for e in errors
            if e["Type"] == "Erreur" or (include_warnings and e["Type"] == "Avertissement")]
    groups: dict[tuple, dict] = {}
    for e in kept:
        row_i = e["Numéro de la ligne"] - 3
        if row_i in skip:
            continue
        role = _role(e["Nom de la colonne"])
        kind = e.get("kind", "other")
        col_i = e["Numéro de la colonne"] - 1
        g = groups.setdefault((role, kind), {
            "role": role, "kind": kind, "severity": e["Type"],
            "cols": set(), "cells": [], "values": {},
        })
        g["cols"].add(col_i)
        cell = [row_i, col_i]
        g["cells"].append(cell)
        vb = g["values"].setdefault(e.get("value", ""), {"count": 0, "cells": []})
        vb["count"] += 1
        vb["cells"].append(cell)
    return groups, cols_by_name


def build_plan(imp: ImportType, errors: list[dict], skip_rows=None,
               include_warnings=False, only: str | None = None) -> dict:
    """Group errors by (role, kind). `only`='auto'|'manual' filters the groups."""
    groups, cols_by_name = _group_errors(imp, errors, skip_rows, include_warnings)
    tables = registry.tables
    out = []
    for (role, kind), g in groups.items():
        auto = _is_auto(role, kind)
        if only == "auto" and not auto:
            continue
        if only == "manual" and auto:
            continue
        # reference table for a coded role (Type de voie uses btq)
        ref = None
        conditional = False
        for ci in g["cols"]:
            cdef = imp.columns[ci] if ci < len(imp.columns) else {}
            if cdef.get("ref_table"):
                ref = cdef["ref_table"]
                break
            if cdef.get("conditional_code", {}).get("ref_table"):
                ref = cdef["conditional_code"]["ref_table"]      # e.g. APE → naf_ape
                conditional = True
                break
        values = []
        for val, vb in g["values"].items():
            entry = {"value": val, "count": vb["count"], "cells": vb["cells"],
                     "rows": sorted({c[0] for c in vb["cells"]})}
            if kind == "code" and ref == "naf_ape":
                entry["candidates"] = naf_candidates(val, tables)     # match by code
            elif kind == "code" and ref:
                entry["candidates"] = code_candidates(val, ref, tables)
            values.append(entry)
        values.sort(key=lambda v: -v["count"])
        is_identifier = any(imp.columns[ci].get("identifier")
                            for ci in g["cols"] if ci < len(imp.columns))
        out.append({
            "id": f"{role}:{kind}",
            "role": role, "col_name": role, "kind": kind,
            "cols": sorted(g["cols"]),
            "severity": g["severity"], "auto": auto,
            "label": _KIND_LABEL.get(kind, kind),
            "count": len(g["cells"]),
            "identifier": is_identifier,          # e.g. Code* → offer auto-generation
            "conditional": conditional,           # e.g. APE → no "clear" (would re-trigger required)
            "values": values,
        })
    out.sort(key=lambda x: (x["severity"] != "Erreur", -x["count"]))
    return {
        "groups": out,
        "error_count": sum(1 for e in errors if e["Type"] == "Erreur"),
        "warning_count": sum(1 for e in errors if e["Type"] == "Avertissement"),
    }


# ------------------------------------------------------------- application ----

import re as _re_ids


def apply_correction(imp: ImportType, headers, rows, corr: dict) -> list[list[str]]:
    """
    strategy: clean | truncate | reformat | first_number | set_code | set_value
              | clear | delete_rows
    Targeting: `cols` (list) or `col`, restricted to cells equal to `value`;
    or explicit `cells`; or `rows` for delete_rows.
    """
    cols_by_idx = {c["col_index"]: c for c in imp.columns}
    strategy = corr.get("strategy")
    value = corr.get("value")
    target_cols = corr.get("cols")
    if target_cols is None and corr.get("col") is not None:
        target_cols = [corr["col"]]
    new_rows = [list(r) for r in rows]

    if strategy == "delete_rows":
        drop = set(corr.get("rows") or [])
        if not drop and corr.get("cells"):
            drop = {c[0] for c in corr["cells"]}
        return [r for i, r in enumerate(new_rows) if i not in drop]

    def transform(cell, coldef):
        if strategy == "clear":
            return ""
        if strategy in ("set_value", "set_code"):
            return corr.get("new_value", "")
        if strategy == "clean":
            return _clean_number(cell)
        if strategy == "clean_code":
            return _re_ids.sub(r"[^0-9A-Za-z]", "", cell).upper()   # e.g. "62.01 z" → "6201Z"
        if strategy == "first_number":
            return _first_number(cell)
        if strategy == "truncate":
            ml = coldef.get("max_len")
            return cell[:ml] if ml else cell
        if strategy == "reformat":
            r = _reformat_date(cell)
            return r if r is not None else cell
        return cell

    coords = corr.get("cells")
    if not coords:
        coords = []
        for ri, r in enumerate(new_rows):
            for ci in (target_cols or []):
                if ci >= len(r):
                    continue
                if value is not None and r[ci] != value:
                    continue
                coords.append([ri, ci])

    for ri, ci in coords:
        if 0 <= ri < len(new_rows) and 0 <= ci < len(new_rows[ri]):
            new_rows[ri][ci] = transform(new_rows[ri][ci], cols_by_idx.get(ci + 1, {}))
    return new_rows


# --------------------------------------------------- the automatic phase ----

def auto_correct(imp: ImportType, headers, rows):
    """
    Apply every unambiguous fix and return (new_rows, summary, manual_plan).
    `summary` is a list of structured entries {icon, title, count, detail} so the
    UI can render a clean, scannable recap.
    """
    tables = registry.tables
    summary = []
    new_rows = [list(r) for r in rows]

    # 0) drop totals / empty rows
    junk = detect_junk_rows(imp, headers, new_rows)
    if junk:
        new_rows = apply_correction(imp, headers, new_rows,
                                    {"strategy": "delete_rows", "rows": [j["row"] for j in junk]})
        summary.append({"icon": "🧹", "title": "Lignes non-données supprimées",
                        "count": len(junk), "detail": "totaux / lignes vides"})

    # 1) group the current errors+warnings by role, keep only the automatic ones
    errors = validate_errors(imp, headers, new_rows)
    plan = build_plan(imp, errors, include_warnings=True, only="auto")

    for g in plan["groups"]:
        role, kind, cols = g["role"], g["kind"], g["cols"]
        cells = [c for v in g["values"] for c in v["cells"]]   # only the flagged cells

        if kind in ("number", "format"):
            # APE (conditional NAF code) keeps its trailing letter → clean_code
            is_code_col = any(imp.columns[ci].get("conditional_code") for ci in cols
                              if ci < len(imp.columns))
            strat = "clean_code" if is_code_col else "clean"
            new_rows = apply_correction(imp, headers, new_rows,
                                        {"cells": cells, "strategy": strat})
            summary.append({"icon": "💶", "title": f"{role} normalisé",
                            "count": g["count"], "detail": "€ et espaces retirés"})

        elif kind == "length" and "N° de voie" in role:
            ex = g["values"][0]["value"]
            new_rows = apply_correction(imp, headers, new_rows,
                                        {"cells": cells, "strategy": "first_number"})
            summary.append({"icon": "🏠", "title": f"{role} réduit au 1er numéro",
                            "count": g["count"], "detail": f"ex. « {ex} » → « {_first_number(ex)} »"})

        elif kind == "length":
            ex = g["values"][0]["value"]
            ml = next((imp.columns[c].get("max_len") for c in cols if imp.columns[c].get("max_len")), None)
            new_rows = apply_correction(imp, headers, new_rows,
                                        {"cells": cells, "strategy": "truncate"})
            short = ex[:ml] if ml else ex
            summary.append({"icon": "✂️", "title": f"{role} tronqué à la longueur max",
                            "count": g["count"], "detail": f"ex. « {ex[:24]}… » → « {short} »"})

        elif kind == "code" and "Forme juridique" in role:
            ref = next((imp.columns[c].get("ref_table") for c in cols if imp.columns[c].get("ref_table")), "formes")
            items, total = [], 0
            for v in g["values"]:
                bc = best_code(v["value"], ref, tables)
                if not bc:
                    continue
                code, label, _ = bc
                new_rows = apply_correction(imp, headers, new_rows,
                                            {"cols": cols, "strategy": "set_code",
                                             "value": v["value"], "new_value": code})
                items.append(f"« {v['value'][:34]} » → <b>{code}</b> ({label[:26]}) ×{v['count']}")
                total += v["count"]
            if items:
                summary.append({"icon": "🏛️", "title": "Formes juridiques converties en code",
                                "count": total, "items": items})

    manual_errors = validate_errors(imp, headers, new_rows)
    manual_plan = build_plan(imp, manual_errors, only="manual")
    return new_rows, summary, manual_plan


# small indirection so this module owns a single import of validate
def validate_errors(imp, headers, rows):
    from .validation import validate
    return validate(imp, headers, rows)


# ============================================= assistant-driven correction ====
# One-click correction used by the LLM assistant: applies every SAFE fix
# (normalisations, legal-form codes, and code choices that clearly match a real
# value like "FRANCE" → FR), and leaves the judgment calls (invalid SIRET,
# missing Code, ambiguous Type de voie…) to the user via the normal cards.

def _is_safe_code_fix(value: str, cand: dict) -> bool:
    """True when the top candidate is clearly the right code for this value,
    so it can be applied without asking the user."""
    if not cand:
        return False
    norm = re.sub(r"[^0-9A-Za-z]", "", str(value)).upper()
    if norm and norm == str(cand.get("code", "")).upper():
        return True                                    # e.g. "62.01Z"/"6201z" → 6201Z
    v = _strip_accents(str(value)).upper().strip()
    lab = _strip_accents(str(cand.get("label", ""))).upper().strip()
    return bool(v) and bool(lab) and fuzz.ratio(v, lab) >= 88   # e.g. "FRANCE" → FR


def assistant_autofix(imp: ImportType, headers, rows):
    """Apply all safe corrections. Returns:
       new_rows, actions (what was done), needs_user (what still needs a choice)."""
    from .validation import validate
    new_rows, summary, _manual = auto_correct(imp, headers, rows)   # warnings + Forme juridique + junk
    actions = list(summary)

    # Safe coded choices (Pays "FRANCE"→FR, APE exact normalisation, …)
    guard = 0
    while guard < 200:
        guard += 1
        errs = validate(imp, headers, new_rows)
        plan = build_plan(imp, errs, only="manual")
        acted = False
        for g in plan["groups"]:
            if g["kind"] != "code":
                continue
            for v in g["values"]:
                cands = v.get("candidates") or []
                if cands and _is_safe_code_fix(v["value"], cands[0]):
                    new_rows = apply_correction(imp, headers, new_rows, {
                        "cols": g["cols"], "strategy": "set_code",
                        "value": v["value"], "new_value": cands[0]["code"]})
                    actions.append({"icon": "🔤",
                                    "title": f"{g['col_name']} : « {v['value']} » → {cands[0]['code']}",
                                    "count": v["count"]})
                    acted = True
                    break
            if acted:
                break
        if not acted:
            break

    # Whatever remains needs a human decision (invalid SIRET, missing Code,
    # ambiguous code, empty required…). We never delete rows automatically.
    errs = validate(imp, headers, new_rows)
    plan = build_plan(imp, errs, only="manual")
    needs_user = [{"col": g["col_name"], "kind": g["kind"], "count": g["count"]}
                  for g in plan["groups"]]
    return new_rows, actions, needs_user
