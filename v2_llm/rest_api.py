"""
REST facade over the import core (same core is also exposed via MCP).

Key endpoints: /imports (list), /imports/resolve (fuzzy name → import),
/imports/{type}/schema (empty template), /imports/{type}/reconcile (column
mapping plan), /imports/{type}/finalize (apply mapping + validate + error
cells), /imports/{type}/import (final import). Serves the chat UI at /.

Run:  python rest_api.py     (or: uvicorn rest_api:app --port 8000)
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

import pandas as pd
from fastapi import Body, FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from core import (
    apply_mapping, build_plan,
    parse_upload, ParserError, precheck, registry, sessions, summarise,
)
from core.corrections import detect_junk_rows
from core.schemas import empty_template_table, full_schema
from core import database as db
from core import llm
from core import llm_client, llm_engine        # v2 : moteur tout-LLM

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)s  %(message)s")
log = logging.getLogger("rest_api")

_SIM_ERRORS_DIR = Path(__file__).resolve().parent / "schemas" / "_first_attempt_errors"

app = FastAPI(
    title="Cegid Tax — Import Server (REST) · version tout-LLM",
    description="Variante où validation / correction / comparaison sont faites par le LLM.",
    version="2.0.0-llm",
)
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)


@app.exception_handler(llm_client.LLMError)
async def _llm_error_handler(request, exc):
    # LLM injoignable / clé manquante → message clair plutôt qu'un 500 opaque
    return JSONResponse(status_code=502, content={
        "detail": {"message": "Le modèle LLM est indisponible.",
                   "error": str(exc)[:400],
                   "hint": "Vérifiez le fichier .env (Azure) et la connectivité. "
                           "Testez via GET /llm/selftest."}})


def _require(import_type: str):
    imp = registry.get(import_type)
    if imp is None:
        raise HTTPException(404, f"Unknown import type '{import_type}'.")
    return imp


_WEB_DIR = Path(__file__).resolve().parent / "web"


# Chat UI, served at root so it is same-origin with the API (no CORS issue).
@app.get("/", include_in_schema=False)
def chat_ui():
    index = _WEB_DIR / "index.html"
    if not index.exists():
        raise HTTPException(404, "UI not found (web/index.html missing).")
    return FileResponse(index)


@app.get("/health")
def health():
    return {
        "status": "ok",
        "server": "Cegid Tax Import Server",
        "version": app.version,
        "imports_loaded": [i.type for i in registry.list()],
        "reference_tables": list(registry.tables.keys()),
    }


@app.get("/imports", summary="List available import types")
def list_imports():
    log.info("GET /imports")
    return {"imports": [i.summary() for i in registry.list()]}


@app.get("/imports/search", summary="Fuzzy-search import types by free text")
def search_imports(q: str = Query(..., description="User's wording / guessed name"),
                   limit: int = Query(5, ge=1, le=20)):
    log.info(f"GET /imports/search q={q!r}")
    return {"query": q, "results": [c.as_dict() for c in registry.search(q, limit)]}


# resolve → decides the chatbot branch (exact / ambiguous / none)
@app.post("/imports/resolve", summary="Resolve free text to one import type")
def resolve_import(payload: dict = Body(..., examples=[{"query": "mecenat beneficiaires"}])):
    query = (payload or {}).get("query", "")
    log.info(f"POST /imports/resolve query={query!r}")
    return registry.resolve(query).as_dict()


@app.get("/imports/{import_type}/schema", summary="Schema + empty template table")
def get_schema(import_type: str):
    log.info(f"GET /imports/{import_type}/schema")
    imp = _require(import_type)
    return full_schema(imp)


# reconcile → plan how file columns map onto the template (order + names)
@app.post("/imports/{import_type}/reconcile", summary="Plan column mapping (order/names)")
async def reconcile_upload(import_type: str, file: UploadFile = File(...)):
    log.info(f"POST /imports/{import_type}/reconcile file={file.filename}")
    imp = _require(import_type)
    content = await file.read()
    try:
        parsed = parse_upload(file.filename, content)
    except ParserError as e:
        raise HTTPException(400, str(e))
    return build_plan(imp, parsed.headers)


# finalize → apply confirmed mapping, validate, return rows + error-cell coords
@app.post("/imports/{import_type}/finalize", summary="Apply mapping, validate, mark error cells")
async def finalize_upload(import_type: str,
                          file: UploadFile = File(...),
                          mapping: str = Form("{}"),
                          rows: int = Query(50, ge=1, le=1000)):
    log.info(f"POST /imports/{import_type}/finalize file={file.filename}")
    imp = _require(import_type)
    content = await file.read()
    try:
        parsed = parse_upload(file.filename, content)
    except ParserError as e:
        raise HTTPException(400, str(e))

    try:
        m = {int(k): int(v) for k, v in json.loads(mapping or "{}").items()}
    except (ValueError, TypeError):
        raise HTTPException(400, "Invalid mapping payload.")

    # A file column must not be mapped to two template columns: that silently
    # drops data and shifts everything. Refuse rather than corrupt.
    used = [v for v in m.values()]
    if len(used) != len(set(used)):
        raise HTTPException(400, "Invalid mapping: a file column is used twice.")

    headers, new_rows = apply_mapping(imp, parsed.headers, parsed.rows, m)
    # fully-empty rows and "TOTAL"/footer lines are never data — drop them up front
    # (keeps row indices stable for the LLM across the whole correction flow)
    new_rows = [r for r in new_rows if any(str(c).strip() for c in r)]
    junk = {j["row"] for j in detect_junk_rows(imp, headers, new_rows)}
    new_rows = [r for i, r in enumerate(new_rows) if i not in junk]

    val = llm_engine.llm_validate(imp, headers, new_rows)       # ← validation par LLM
    issues = val["issues"]
    e_count = sum(1 for i in issues if i["severity"] == "Erreur")
    w_count = sum(1 for i in issues if i["severity"] == "Avertissement")
    return {
        "headers": headers,
        "rows": new_rows,
        "row_count": len(new_rows),
        "cell_errors": llm_engine.issues_to_cell_errors(headers, issues),
        "junk_rows": [],
        "error_count": e_count,
        "warning_count": w_count,
        "valid": e_count == 0 and w_count == 0,
        "_llm": {"seconds": val["seconds"], "usage": val["usage"]},
    }


def _cell_errors(errs: list[dict]) -> list[dict]:
    """Old-shape validation errors → (row, col) cell coordinates for the grid."""
    return [{
        "row": e["Numéro de la ligne"] - 3,
        "col": e["Numéro de la colonne"] - 1,
        "type": e["Type"],
        "kind": e.get("kind", "other"),
        "value": e.get("value", ""),
        "desc": e["Description"],
    } for e in errs]


def _llm_errors(imp, headers, rows) -> list[dict]:
    """Bridge: run LLM validation and return errors in the OLD dict shape, so the
    legacy helpers (summarise, _cell_errors) keep working unchanged."""
    issues = llm_engine.llm_validate(imp, headers, rows)["issues"]
    out = []
    for it in issues:
        try:
            ci = headers.index(it["column"])
        except ValueError:
            continue
        out.append({
            "Type": it["severity"],
            "Numéro de la ligne": it["row"] + 3,
            "Numéro de la colonne": ci + 1,
            "Nom de la colonne": it["column"],
            "Description": it["description"],
            "kind": it["kind"], "value": it["value"],
        })
    return out


# corrections/apply → apply one manual choice (mechanical), then re-validate via LLM
@app.post("/imports/{import_type}/corrections/apply", summary="Apply a correction and re-validate")
def corrections_apply(import_type: str, payload: dict = Body(...)):
    imp = _require(import_type)
    headers = payload.get("headers") or [c["name"] for c in imp.columns]
    rows = payload.get("rows") or []
    corr = payload.get("correction") or {}
    log.info(f"POST /imports/{import_type}/corrections/apply strategy={corr.get('strategy')}")

    new_rows = llm_engine.apply_action(headers, rows, corr) if corr else [list(r) for r in rows]
    val = llm_engine.llm_validate(imp, headers, new_rows)       # re-validation par LLM
    issues = val["issues"]
    plan = llm_engine.plan_from_issues(imp, headers, issues)
    e_count = sum(1 for i in issues if i["severity"] == "Erreur")
    w_count = sum(1 for i in issues if i["severity"] == "Avertissement")
    return {
        "rows": new_rows,
        "cell_errors": llm_engine.issues_to_cell_errors(headers, issues),
        "manual_plan": plan["manual_plan"],
        "error_count": e_count,
        "warning_count": w_count,
        "valid": e_count == 0 and w_count == 0,
        "_llm": {"seconds": val["seconds"], "usage": val["usage"]},
    }


# corrections/auto → LLM finds issues, we apply the auto-fixes, return the manual plan
@app.post("/imports/{import_type}/corrections/auto", summary="Auto-fix (LLM)")
def corrections_auto(import_type: str, payload: dict = Body(...)):
    imp = _require(import_type)
    headers = payload.get("headers") or [c["name"] for c in imp.columns]
    rows = payload.get("rows") or []
    log.info(f"POST /imports/{import_type}/corrections/auto rows={len(rows)}")

    val = llm_engine.llm_validate(imp, headers, rows)
    issues = val["issues"]
    plan = llm_engine.plan_from_issues(imp, headers, issues)
    new_rows = llm_engine.apply_autos(headers, rows, plan["autos"])
    manual_issues = [it for it in issues if not (it["auto_fixable"] and it["suggestion"] != "")]
    e_count = sum(1 for i in manual_issues if i["severity"] == "Erreur")
    w_count = 0        # warnings are the auto-fixed ones
    return {
        "rows": new_rows,
        "summary": plan["summary"],
        "cell_errors": llm_engine.issues_to_cell_errors(headers, manual_issues),
        "manual_plan": plan["manual_plan"],
        "error_count": e_count,
        "warning_count": w_count,
        "valid": e_count == 0,
        "_llm": {"seconds": val["seconds"], "usage": val["usage"]},
    }


# import-rows → import the corrected in-memory rows (used after the correction loop)
@app.post("/imports/{import_type}/import-rows", summary="Import corrected rows")
def import_rows(import_type: str, payload: dict = Body(...)):
    imp = _require(import_type)
    headers = payload.get("headers") or [c["name"] for c in imp.columns]
    rows = payload.get("rows") or []
    junk = {j["row"] for j in detect_junk_rows(imp, headers, rows)}
    rows = [r for i, r in enumerate(rows) if i not in junk]   # never import totals lines
    errs = _llm_errors(imp, headers, rows)
    blocking = [e for e in errs if e["Type"] == "Erreur"]
    if blocking:
        raise HTTPException(422, {"message": "Import rejected — rows still contain errors.",
                                  "error_count": len(blocking)})
    sid = sessions.ensure(None)
    sessions.mark_imported(sid, len(rows))
    return {"status": "success", "imported_rows": len(rows),
            "warning_count": sum(1 for e in errs if e["Type"] == "Avertissement")}


# ============================================================ F8b — database ==
# The database is simulated by a file-backed store (core/database.py). These
# three endpoints are the ONLY seam to the real database; swapping in the real
# one requires no change to the pipeline (compare/select/commit) above them.

@app.post("/imports/{import_type}/db/records", summary="F8b-1 — raw DB lookup by key")
def db_records(import_type: str, payload: dict = Body(...)):
    """Replaceable DB endpoint: given keys (SIRET), return the stored record
    for each, or null when absent."""
    _require(import_type)
    keys = payload.get("keys") or payload.get("sirets") or []
    return {"records": db.records_for(import_type, keys)}


@app.post("/imports/{import_type}/db/compare", summary="F8b-2 — compare file vs DB")
def db_compare(import_type: str, payload: dict = Body(...)):
    """Classify each validated row against the database: new / changed /
    identical, with the exact field differences for changed entities."""
    imp = _require(import_type)
    headers = payload.get("headers") or [c["name"] for c in imp.columns]
    rows = payload.get("rows") or []
    junk = {j["row"] for j in detect_junk_rows(imp, headers, rows)}
    rows = [r for i, r in enumerate(rows) if i not in junk]

    # data access (plumbing): fetch the stored record for each row's key (SIRET)
    store = db.load(import_type)
    stored = [store.get(db._row_key(imp, headers, r)) for r in rows]

    # classification new/changed/identical + field diffs → by the LLM
    val = llm_engine.llm_compare(imp, headers, rows, stored)
    kc = db._key_col(imp)
    ir = headers.index("Raison sociale") if "Raison sociale" in headers else -1
    ic = headers.index("Code*") if "Code*" in headers else -1
    ik = headers.index(kc) if kc in headers else -1
    entities = []
    for e in val["entities"]:
        r = rows[e["row"]] if e["row"] < len(rows) else []
        entities.append({
            "row": e["row"], "state": e["state"], "diffs": e["diffs"],
            "key": db._norm_key(r[ik]) if ik >= 0 and ik < len(r) else "",
            "raison": r[ir] if ir >= 0 and ir < len(r) else "",
            "code": r[ic] if ic >= 0 and ic < len(r) else "",
        })
    counts = {"new": 0, "changed": 0, "identical": 0, "invalid": 0}
    for e in entities:
        counts[e["state"]] = counts.get(e["state"], 0) + 1
    return {"entities": entities, "counts": counts, "db_size": len(store),
            "_llm": {"seconds": val["seconds"], "usage": val["usage"]}}


@app.post("/imports/{import_type}/db/commit", summary="F8b-4 — import selected entities")
def db_commit(import_type: str, payload: dict = Body(...)):
    """Insert new entities, overwrite changed ones (no history). Only the rows
    submitted here are touched; unselected entities are left untouched."""
    imp = _require(import_type)
    headers = payload.get("headers") or [c["name"] for c in imp.columns]
    rows = payload.get("rows") or []
    junk = {j["row"] for j in detect_junk_rows(imp, headers, rows)}
    rows = [r for i, r in enumerate(rows) if i not in junk]
    if not rows:
        raise HTTPException(422, {"message": "Empty selection — nothing to import."})
    summary = db.commit(import_type, headers, rows)
    return {"status": "success", **summary}


# ========================================================= LLM assistant =====
# Free-text Q&A layer. Enriches the client context with schema facts/rules so
# the model (or the built-in fallback) answers the user's actual situation.

_RULES = {
    "SOCIETES": [
        "SIRET : 14 chiffres + clé de Luhn ; espaces normalisés, texte = erreur",
        "Pays : code ISO (FR, DE…) ; un libellé est proposé en correction",
        "APE : code NAF, obligatoire seulement si « TVA-AU » est dans Référentiel",
        "Code : clé métier unique du client, saisie manuelle si manquante",
        "Comparaison base par SIRET : nouvelle / modifiée / identique, sans doublon",
    ],
    "2069RCI-IV": [
        "Forme juridique : convertie en code (référentiel des formes)",
        "Type de voie : B/T/Q (Bis/Ter/Quater) — choix de l'utilisateur",
        "Montants : € et espaces normalisés automatiquement",
    ],
}


@app.get("/llm/status", summary="LLM engine status (v2 = all-LLM)")
def llm_status():
    return llm_client.status()


@app.get("/llm/selftest", summary="Quick Azure/LLM connectivity check")
def llm_selftest():
    return llm_client.selftest()


@app.get("/llm/metrics", summary="Cumulative LLM cost this session (calls, tokens, time)")
def llm_metrics():
    return dict(llm_client.METRICS)


@app.post("/llm/metrics/reset", summary="Reset the LLM metrics counter")
def llm_metrics_reset():
    llm_client.reset_metrics()
    return dict(llm_client.METRICS)


@app.post("/chat", summary="Free-text assistant (LLM if configured, else fallback)")
def chat(payload: dict = Body(...)):
    message = (payload.get("message") or "").strip()
    if not message:
        raise HTTPException(422, {"message": "Empty message."})
    ctx = dict(payload.get("context") or {})
    t = ctx.get("type")
    if t and t in registry._imports:                     # enrich with schema facts
        imp = registry.get(t)
        ctx["label"] = imp.label
        ctx["required"] = [c["name"] for c in imp.columns if c.get("required")]
        ctx["rules"] = _RULES.get(t, [])
        ctx["columns"] = [{
            "name": c["name"], "type": c.get("type", "Texte"),
            "required": bool(c.get("required")),
            "coded": bool(c.get("is_code") or c.get("conditional_code")),
        } for c in imp.columns]
        ctx["col_count"] = len(imp.columns)
        # a small live sample of the database, when relevant
        try:
            recs = db.all_records(t)
            ctx["db"] = ctx.get("db", len(recs))
            ctx["db_sample"] = [{"Code": r.get("Code*", ""), "Raison sociale": r.get("Raison sociale", ""),
                                 "SIRET": r.get("SIRET*", ""), "Pays": r.get("Pays*", ""),
                                 "Mis à jour le": r.get("_updated_at", "")} for r in recs[:8]]
        except Exception:
            pass
    # readable sample of the uploaded file (first rows), for content questions
    headers = ctx.get("headers")
    rows = ctx.get("rows")
    if headers and rows:
        ctx["sample_rows"] = [dict(zip(headers, r)) for r in rows[:8]]
    res = llm.answer(message, ctx)
    log.info(f"POST /chat source={res.get('source')} len={len(res.get('reply',''))}")
    return res


@app.post("/imports/{import_type}/assist/fix", summary="Assistant: apply all safe corrections")
def assist_fix(import_type: str, payload: dict = Body(...)):
    """LLM-assisted correction: apply every safe fix, explain it, and return
    what still needs the user's decision (handled by the normal manual cards)."""
    imp = _require(import_type)
    headers = payload.get("headers") or [c["name"] for c in imp.columns]
    rows = payload.get("rows") or []
    # LLM validation → apply the auto-fixes it proposes; the rest stays for the user
    val = llm_engine.llm_validate(imp, headers, rows)
    issues = val["issues"]
    plan = llm_engine.plan_from_issues(imp, headers, issues)
    new_rows = llm_engine.apply_autos(headers, rows, plan["autos"])
    actions = plan["summary"]
    needs_user = [{"col": g["col_name"], "kind": g["kind"], "count": g["count"]}
                  for g in plan["manual_plan"]["groups"]]
    ctx = dict(payload.get("context") or {}); ctx["type"] = import_type
    expl = llm.explain_fix(actions, needs_user, ctx)
    manual_issues = [it for it in issues if not (it["auto_fixable"] and it["suggestion"] != "")]
    return {
        "rows": new_rows,
        "cell_errors": llm_engine.issues_to_cell_errors(headers, manual_issues),
        "actions": actions,
        "needs_user": needs_user,
        "reply": expl["reply"],
        "source": expl["source"],
        "manual_plan": plan["manual_plan"],
        "error_count": sum(1 for i in manual_issues if i["severity"] == "Erreur"),
        "warning_count": 0,
        "valid": not any(i["severity"] == "Erreur" for i in manual_issues),
        "_llm": {"seconds": val["seconds"], "usage": val["usage"]},
    }


@app.get("/imports/{import_type}/db/all", summary="List all stored entities (table view)")
def db_all(import_type: str):
    _require(import_type)
    records = db.all_records(import_type)
    return {"records": records, "count": len(records)}


@app.post("/imports/{import_type}/db/reset", summary="Reset the simulated DB (testing)")
def db_reset(import_type: str):
    _require(import_type)
    db.reset(import_type)
    return {"status": "reset", "db_size": 0}


# Condition 1: structural pre-check (non-interactive variant, kept for tests)
@app.post("/imports/{import_type}/check", summary="Pre-check: column order/names + required fields")
async def check_upload(import_type: str, file: UploadFile = File(...), rows: int = Query(20, ge=1, le=500)):
    log.info(f"POST /imports/{import_type}/check file={file.filename}")
    imp = _require(import_type)
    content = await file.read()
    try:
        parsed = parse_upload(file.filename, content)
    except ParserError as e:
        raise HTTPException(400, str(e))
    report = precheck(imp, parsed.headers, parsed.rows)
    report["preview"] = {"import_type": import_type, **parsed.preview(rows)}
    return report


@app.post("/imports/{import_type}/preview", summary="Parse upload, return rows for the table")
async def preview_upload(import_type: str,
                         file: UploadFile = File(...),
                         rows: int = Query(20, ge=1, le=500)):
    log.info(f"POST /imports/{import_type}/preview file={file.filename}")
    _require(import_type)
    content = await file.read()
    try:
        parsed = parse_upload(file.filename, content)
    except ParserError as e:
        raise HTTPException(400, str(e))
    return {"import_type": import_type, **parsed.preview(rows)}


@app.post("/imports/{import_type}/validate", summary="Validate a file")
async def validate_import(import_type: str,
                          file: UploadFile = File(...),
                          x_session_id: Optional[str] = Header(None),
                          x_first_attempt: Optional[str] = Header(None)):
    imp = _require(import_type)
    sid = sessions.ensure(x_session_id)
    attempt = sessions.bump_attempt(sid)
    content = await file.read()

    # X-First-Attempt: true replays the product's recorded errors (for the
    # upcoming correction-loop demo). Otherwise validation is always real.
    sim = _SIM_ERRORS_DIR / f"{import_type}.xlsx"
    if x_first_attempt == "true" and sim.exists():
        errs = pd.read_excel(sim).to_dict(orient="records")
        resp = summarise(errs, sid)
        resp.update(attempt=attempt, mode="simulated_first_attempt")
        return JSONResponse(resp)

    try:
        parsed = parse_upload(file.filename, content)
    except ParserError as e:
        raise HTTPException(400, str(e))

    errs = _llm_errors(imp, parsed.headers, parsed.rows)
    resp = summarise(errs, sid)
    resp.update(attempt=attempt, mode="real_validation")
    sessions.set_status(sid, "ready_to_import" if resp["valid"] else "has_errors")
    return JSONResponse(resp)


@app.post("/imports/{import_type}/import", summary="Final import")
async def do_import(import_type: str,
                    file: UploadFile = File(...),
                    x_session_id: Optional[str] = Header(None)):
    imp = _require(import_type)
    sid = sessions.ensure(x_session_id)
    content = await file.read()
    try:
        parsed = parse_upload(file.filename, content)
    except ParserError as e:
        raise HTTPException(400, str(e))

    errs = _llm_errors(imp, parsed.headers, parsed.rows)
    blocking = [e for e in errs if e["Type"] == "Erreur"]
    if blocking:
        raise HTTPException(422, {"message": "Import rejected — file contains errors.",
                                  "error_count": len(blocking), "errors": blocking})

    sessions.mark_imported(sid, parsed.row_count)
    warnings = [e for e in errs if e["Type"] == "Avertissement"]
    return {
        "session_id": sid, "status": "success", "form_id": parsed.form_id,
        "imported_rows": parsed.row_count, "warning_count": len(warnings),
        "warnings": warnings,
        "message": f"Import completed: {parsed.row_count} rows imported.",
    }


@app.get("/sessions/{session_id}")
def get_session(session_id: str):
    s = sessions.get(session_id)
    if s is None:
        raise HTTPException(404, f"Session '{session_id}' not found.")
    return {"session_id": session_id, **s}


if __name__ == "__main__":
    import uvicorn
    print("\n" + "=" * 56)
    print("  Cegid Tax — Import Server (REST)")
    print("  Chat UI : http://localhost:8000/")
    print("  API docs: http://localhost:8000/docs")
    print(f"  Imports loaded: {[i.type for i in registry.list()]}")
    print("=" * 56 + "\n")
    uvicorn.run("rest_api:app", host="0.0.0.0", port=8000, reload=False)
