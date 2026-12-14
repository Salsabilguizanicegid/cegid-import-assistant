"""
Structural pre-check (Condition 1), run at upload before filling the template:
  1. column order matches the template,
  2. column names match,
  3. required fields present (incl. conditional rules from validation).
"""

from __future__ import annotations

from .registry import ImportType
from .validation import _CONDITIONAL_GROUPS, _is_blank


def check_columns(imp: ImportType, headers: list[str]) -> dict:
    """Compare the uploaded header row to the template: same names, same order."""
    expected = [c["name"] for c in imp.columns]
    got = [str(h).strip() for h in headers]
    expected_set, got_set = set(expected), set(got)

    missing = [c for c in expected if c not in got_set]      # template cols absent from file
    extra = [c for c in got if c not in expected_set]        # file cols not in template
    misordered = []                                          # right name, wrong position
    for i in range(min(len(expected), len(got))):
        if got[i] != expected[i]:
            misordered.append({"position": i + 1, "expected": expected[i], "got": got[i]})

    names_ok = not missing and not extra
    order_ok = got == expected
    return {
        "ok": order_ok and names_ok,
        "order_ok": order_ok,
        "names_ok": names_ok,
        "expected_count": len(expected),
        "got_count": len(got),
        "missing": missing,
        "extra": extra,
        "misordered": misordered,
    }


def check_required(imp: ImportType, headers: list[str], rows: list[list[str]]) -> list[dict]:
    """
    Find required-but-empty cells, honouring the conditional rules.
    Only required-field issues — code/date/number checks belong to /validate.
    """
    cols_by_name = {c["name"].strip(): c for c in imp.columns}
    conditional = _CONDITIONAL_GROUPS.get(imp.type, {})

    gated: dict[int, str] = {}
    for trigger, idxs in conditional.items():
        for i in idxs:
            gated[i] = trigger

    issues: list[dict] = []
    for r_i, row in enumerate(rows):
        line = r_i + 3  # +1 form marker, +1 header, +1 for 1-based
        record = dict(zip(headers, row))
        present = {t: not _is_blank(record.get(t, "")) for t in conditional}

        for name, col in cols_by_name.items():
            if not col.get("required"):
                continue
            if not _is_blank(record.get(name, "")):
                continue
            idx = col["col_index"]
            trigger = gated.get(idx)
            if trigger is not None and not present.get(trigger, False):
                continue  # dependent field, trigger absent → not required here
            reason = f"obligatoire car « {trigger} » est renseigné" if trigger else "obligatoire"
            issues.append({"line": line, "col_index": idx, "col_name": name, "reason": reason})
    return issues


def precheck(imp: ImportType, headers: list[str], rows: list[list[str]]) -> dict:
    """Run Condition 1 and return a structured, render-ready report."""
    cols = check_columns(imp, headers)
    required = check_required(imp, headers, rows)
    return {
        "ok": cols["ok"] and not required,
        "columns": cols,
        "required_issues": required,
        "messages": _messages(cols, required),
    }


def _messages(cols: dict, required: list[dict]) -> list[str]:
    """Human-readable summary lines the chatbot can show directly."""
    msgs: list[str] = []
    if cols["ok"]:
        msgs.append(f"Colonnes conformes ({cols['expected_count']} colonnes, bon ordre).")
    else:
        if cols["missing"]:
            msgs.append("Colonnes manquantes : " + ", ".join(cols["missing"]))
        if cols["extra"]:
            msgs.append("Colonnes en trop : " + ", ".join(cols["extra"]))
        if cols["misordered"] and not cols["missing"] and not cols["extra"]:
            first = cols["misordered"][0]
            msgs.append(
                f"Ordre incorrect : en position {first['position']} le fichier a "
                f"« {first['got']} » au lieu de « {first['expected']} »."
            )
    if required:
        n = len(required)
        msgs.append(f"{n} champ(s) obligatoire(s) manquant(s).")
    return msgs
