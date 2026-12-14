"""
core/reconcile.py — Interactive column reconciliation (upload step)
===================================================================

Runs when the user uploads a file, BEFORE the table is filled. It maps the
file's columns onto the template's columns so that:

  * columns in the WRONG ORDER are silently reordered (deterministic, no ask);
  * a column whose NAME isn't an exact match is offered as a CHOICE: the chatbot
    shows the ranked list of candidate template columns and the user clicks the
    right one (important when several columns look alike, e.g. all the
    "Bénéficiaire - …" fields);
  * columns matching nothing are flagged as extra.

The plan is produced here (pure logic); the chatbot drives the choices and then
calls :func:`apply_mapping` to rebuild the rows in template order.
"""

from __future__ import annotations

import unicodedata

from rapidfuzz import fuzz

from .registry import ImportType

# A candidate template column is offered when it scores at/above this.
CANDIDATE_FLOOR = 45.0
MAX_CANDIDATES = 5


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.lower().split())


def _score(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    return max(fuzz.token_set_ratio(a, b), fuzz.WRatio(a, b))


def build_plan(imp: ImportType, headers: list[str]) -> dict:
    """
    Match uploaded ``headers`` against the template columns.

    Returns a render-ready plan:
      template_order : template column names, in order
      mappings       : one entry per FILE column
                       {file_index, file_col, status, template_index,
                        template_col, candidates:[{template_index,template_col,score}]}
                       status ∈ exact | choice | extra
      choices        : subset with status 'choice' (need the user to pick)
      extra          : file columns matching nothing
      order_ok       : exact matches already in template order
      auto_ok        : nothing to ask, nothing to reorder
    """
    template = [c["name"] for c in imp.columns]
    used: set[int] = set()
    mappings: list[dict] = []

    # 1) exact matches first (name-identical, accent/case-insensitive) → locked
    for fi, h in enumerate(headers):
        hit = None
        for ti, t in enumerate(template):
            if ti in used:
                continue
            if _norm(h) == _norm(t):
                hit = ti
                break
        if hit is not None:
            used.add(hit)
            mappings.append({"file_index": fi, "file_col": h, "status": "exact",
                             "template_index": hit, "template_col": template[hit],
                             "candidates": []})
        else:
            mappings.append({"file_index": fi, "file_col": h, "status": "pending",
                             "template_index": None, "template_col": None, "candidates": []})

    # 2) for every non-exact file column, rank the REMAINING template columns and
    #    offer them as candidates for the user to choose from.
    for m in mappings:
        if m["status"] != "pending":
            continue
        scored = []
        for ti, t in enumerate(template):
            if ti in used:
                continue
            scored.append((round(_score(m["file_col"], t), 1), ti, t))
        scored.sort(key=lambda x: x[0], reverse=True)
        cands = [{"template_index": ti, "template_col": t, "score": s}
                 for s, ti, t in scored[:MAX_CANDIDATES] if s >= CANDIDATE_FLOOR]
        if cands:
            m["status"] = "choice"
            m["candidates"] = cands
        else:
            m["status"] = "extra"

    exacts = [m for m in mappings if m["status"] == "exact"]
    order_ok = (len(exacts) == len(template)
                and all(m["file_index"] == m["template_index"] for m in exacts))
    auto_ok = order_ok and all(m["status"] == "exact" for m in mappings)

    return {
        "template_order": template,
        "mappings": mappings,
        "choices": [m for m in mappings if m["status"] == "choice"],
        "extra": [m for m in mappings if m["status"] == "extra"],
        "order_ok": order_ok,
        "auto_ok": auto_ok,
    }


def apply_mapping(imp: ImportType, headers: list[str], rows: list[list[str]],
                  mapping: dict[int, int]) -> tuple[list[str], list[list[str]]]:
    """
    Rebuild rows in TEMPLATE order using ``mapping`` (template_index → file_index).
    Template columns with no mapped file column are filled empty.
    """
    template = [c["name"] for c in imp.columns]
    new_rows: list[list[str]] = []
    for r in rows:
        out = []
        for ti in range(len(template)):
            fi = mapping.get(ti)
            out.append(r[fi] if (fi is not None and fi < len(r)) else "")
        new_rows.append(out)
    return template, new_rows
