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

from fastapi import Body, FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from core import (
    apply_correction, apply_mapping, build_correction_plan, build_plan,
    parse_upload, ParserError, precheck, registry, sessions, summarise, validate,
)
from core.corrections import detect_junk_rows, auto_correct, build_plan as build_manual_plan
from core.schemas import empty_template_table, full_schema
from core import database as db
from core import llm
from core import assistant

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)s  %(message)s")
log = logging.getLogger("rest_api")

_SIM_ERRORS_DIR = Path(__file__).resolve().parent / "schemas" / "_first_attempt_errors"

app = FastAPI(
    title="Cegid Tax — Import Server (REST)",
    description="Backbone for the universal import chatbot. Same core also exposed over MCP.",
    version="2.0.0",
)
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)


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
    # fully-empty rows are never data — drop them silently
    new_rows = [r for r in new_rows if any(str(c).strip() for c in r)]
    errs = validate(imp, headers, new_rows)
    junk = detect_junk_rows(imp, headers, new_rows)

    e_count = sum(1 for e in errs if e["Type"] == "Erreur")
    w_count = sum(1 for e in errs if e["Type"] == "Avertissement")
    return {
        "headers": headers,
        "rows": new_rows,
        "row_count": len(new_rows),
        "cell_errors": _cell_errors(errs),
        "junk_rows": junk,
        "error_count": e_count,
        "warning_count": w_count,
        "valid": e_count == 0 and w_count == 0,
    }


def _cell_errors(errs: list[dict]) -> list[dict]:
    """Validation errors → (row, col) cell coordinates for the grid."""
    return [{
        "row": e["Numéro de la ligne"] - 3,
        "col": e["Numéro de la colonne"] - 1,
        "type": e["Type"],
        "kind": e.get("kind", "other"),
        "value": e.get("value", ""),
        "desc": e["Description"],
    } for e in errs]


# corrections/apply → apply one grouped / per-value / manual fix, re-validate, replan
@app.post("/imports/{import_type}/corrections/apply", summary="Apply a correction and re-validate")
def corrections_apply(import_type: str, payload: dict = Body(...)):
    imp = _require(import_type)
    headers = payload.get("headers") or [c["name"] for c in imp.columns]
    rows = payload.get("rows") or []
    corr = payload.get("correction") or {}
    warn = bool(payload.get("include_warnings"))
    log.info(f"POST /imports/{import_type}/corrections/apply strategy={corr.get('strategy')}")

    new_rows = apply_correction(imp, headers, rows, corr) if corr else [list(r) for r in rows]
    errs = validate(imp, headers, new_rows)
    e_count = sum(1 for e in errs if e["Type"] == "Erreur")
    w_count = sum(1 for e in errs if e["Type"] == "Avertissement")
    return {
        "rows": new_rows,
        "cell_errors": _cell_errors(errs),
        "manual_plan": build_manual_plan(imp, errs, only="manual"),
        "error_count": e_count,
        "warning_count": w_count,
        "valid": e_count == 0 and w_count == 0,
    }


# corrections/auto → apply every unambiguous fix at once, return a summary + the
# remaining manual choices (Type de voie). This is what keeps the chat fast.
@app.post("/imports/{import_type}/corrections/auto", summary="Auto-fix warnings + legal forms")
def corrections_auto(import_type: str, payload: dict = Body(...)):
    imp = _require(import_type)
    headers = payload.get("headers") or [c["name"] for c in imp.columns]
    rows = payload.get("rows") or []
    log.info(f"POST /imports/{import_type}/corrections/auto rows={len(rows)}")
    new_rows, summary, manual_plan = auto_correct(imp, headers, rows)
    errs = validate(imp, headers, new_rows)
    e_count = sum(1 for e in errs if e["Type"] == "Erreur")
    w_count = sum(1 for e in errs if e["Type"] == "Avertissement")
    return {
        "rows": new_rows,
        "summary": summary,
        "cell_errors": _cell_errors(errs),
        "manual_plan": manual_plan,
        "error_count": e_count,
        "warning_count": w_count,
        "valid": e_count == 0 and w_count == 0,
    }


# import-rows → import the corrected in-memory rows (used after the correction loop)
@app.post("/imports/{import_type}/import-rows", summary="Import corrected rows")
def import_rows(import_type: str, payload: dict = Body(...)):
    imp = _require(import_type)
    headers = payload.get("headers") or [c["name"] for c in imp.columns]
    rows = payload.get("rows") or []
    junk = {j["row"] for j in detect_junk_rows(imp, headers, rows)}
    rows = [r for i, r in enumerate(rows) if i not in junk]   # never import totals lines
    errs = validate(imp, headers, rows)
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
    entities = db.compare(import_type, headers, rows)
    counts = {"new": 0, "changed": 0, "identical": 0, "invalid": 0}
    for e in entities:
        counts[e["state"]] = counts.get(e["state"], 0) + 1
    return {"entities": entities, "counts": counts, "db_size": len(db.load(import_type))}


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


@app.get("/llm/status", summary="Is a real LLM configured?")
def llm_status():
    return llm.status()


@app.get("/llm/selftest", summary="Test rapide de connexion au LLM configuré")
def llm_selftest():
    return llm.selftest()


@app.post("/imports/{import_type}/assistant",
          summary="Assistant conversationnel : comprend une demande libre et AGIT sur le fichier")
def assistant_turn(import_type: str, payload: dict = Body(...)):
    """Couche « Collecteur augmenté » : diagnostic métier, édition d'une société,
    guidage, aide au remplissage, correction de masse (rapport 3 catégories) et
    interrogation du fichier. Le LLM classe l'intention ; le moteur de règles
    exécute — aucune donnée inventée. `memory` transporte les corrections
    refusées et le dernier rapport (renvoyé pour être re-posté au tour suivant)."""
    imp = _require(import_type)
    message = (payload.get("message") or "").strip()
    if not message:
        raise HTTPException(422, {"message": "Message vide."})
    headers = payload.get("headers") or [c["name"] for c in imp.columns]
    rows = payload.get("rows") or []
    memory = payload.get("memory") or {}
    context = dict(payload.get("context") or {})
    context["type"] = import_type
    log.info(f"POST /imports/{import_type}/assistant msg={message[:60]!r}")
    return assistant.handle(imp, headers, rows, message, memory=memory, context=context)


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
    from core.corrections import assistant_autofix
    new_rows, actions, needs_user = assistant_autofix(imp, headers, rows)
    errs = validate(imp, headers, new_rows)
    ctx = dict(payload.get("context") or {})
    ctx["type"] = import_type
    expl = llm.explain_fix(actions, needs_user, ctx)
    return {
        "rows": new_rows,
        "cell_errors": _cell_errors(errs),
        "actions": actions,
        "needs_user": needs_user,
        "reply": expl["reply"],
        "source": expl["source"],
        "manual_plan": build_manual_plan(imp, errs, only="manual"),
        "error_count": sum(1 for e in errs if e["Type"] == "Erreur"),
        "warning_count": sum(1 for e in errs if e["Type"] == "Avertissement"),
        "valid": not any(e["Type"] == "Erreur" for e in errs),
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
        import pandas as pd  # import paresseux (chemin de démo simulée uniquement)
        errs = pd.read_excel(sim).to_dict(orient="records")
        resp = summarise(errs, sid)
        resp.update(attempt=attempt, mode="simulated_first_attempt")
        return JSONResponse(resp)

    try:
        parsed = parse_upload(file.filename, content)
    except ParserError as e:
        raise HTTPException(400, str(e))

    errs = validate(imp, parsed.headers, parsed.rows)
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

    errs = validate(imp, parsed.headers, parsed.rows)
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
