"""
tests/test_llm.py — assistant LLM (routage + mode de secours contextuel)

Ces tests couvrent le mode de secours (sans clé API) : il doit répondre et
utiliser le contexte. Le chemin "vrai LLM" dépend d'une clé externe et n'est
pas testé ici.
"""
import os
from core import llm


def test_status_defaults_to_fallback():
    # dans l'environnement de test, aucune clé → pas de vrai LLM
    s = llm.status()
    assert s["available"] in (True, False)
    # un .env (Azure) peut configurer un vrai LLM : on ne force le mode secours
    # que si AUCUNE clé n'est présente (y compris Azure).
    if not any(os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY",
                                           "AZURE_OPENAI_API_KEY", "LLM_API_KEY")):
        assert s["available"] is False
        assert s["provider"] == "fallback"
    if not llm.available():
        assert s["provider"] == "fallback"


def test_fallback_answers_siret():
    r = llm.answer("c'est quoi un SIRET ?", {})
    assert r["source"] == "fallback"
    assert "SIRET" in r["reply"] and "Luhn" in r["reply"]


def test_fallback_lists_imports():
    r = llm.answer("quels imports sont disponibles ?", {})
    assert "Sociétés" in r["reply"] or "2069" in r["reply"]


def test_fallback_uses_error_context():
    ctx = {"type": "SOCIETES", "error_count": 3, "warning_count": 1,
           "error_examples": [{"col": "SIRET*", "desc": "'N/A' n'est pas un SIRET"}]}
    r = llm.answer("pourquoi mon fichier a des erreurs ?", ctx)
    assert "3" in r["reply"] and "SIRET" in r["reply"]


def test_fallback_uses_db_context():
    r = llm.answer("combien de sociétés dans la base ?", {"db": 12})
    assert "12" in r["reply"]


def test_fallback_explains_ape():
    r = llm.answer("à quoi sert le code APE ?", {})
    assert "APE" in r["reply"] and ("NAF" in r["reply"] or "TVA-AU" in r["reply"])


# -------- correction assistée (safe fixes + ce qui reste à l'utilisateur) -----
def _soc_rows():
    from core import registry, parse_upload, apply_mapping, build_plan as reconcile
    imp = registry.get("SOCIETES")
    p = parse_upload("f.csv", open("data/SOCIETES_complexe.csv", "rb").read())
    plan = reconcile(imp, p.headers)
    mapping = {m["template_index"]: m["file_index"] for m in plan["mappings"] if m["status"] == "exact"}
    for ch in plan.get("choices", []):
        mapping[ch["candidates"][0]["template_index"]] = ch["file_index"]
    hdr, rows = apply_mapping(imp, p.headers, p.rows, mapping)
    return imp, hdr, [r for r in rows if any(str(c).strip() for c in r)]


def test_assistant_autofix_applies_safe_and_defers_rest():
    from core.corrections import assistant_autofix
    from core.validation import validate
    imp, hdr, rows = _soc_rows()
    new, actions, needs = assistant_autofix(imp, hdr, rows)
    titles = " ".join(a["title"] for a in actions)
    # safe fixes applied automatically
    assert "FR" in titles and "DE" in titles            # FRANCE→FR, ALLEMAGNE→DE
    # Pays no longer has textual country names
    iP = hdr.index("Pays*")
    assert all(r[iP] in ("", "FR", "DE") for r in new)
    # judgment calls are deferred, not auto-deleted
    kinds = {n["kind"] for n in needs}
    assert "siret" in kinds and "required" in kinds
    # no row was silently dropped for those (they still exist to be decided)
    assert len(new) >= len(rows) - 1                    # only the TOTAL junk row removed


def test_assistant_autofix_never_deletes_for_missing_code():
    # a missing Code (client key) must be left to the user, never auto-handled
    from core.corrections import assistant_autofix
    imp, hdr, rows = _soc_rows()
    _, _, needs = assistant_autofix(imp, hdr, rows)
    assert any(n["col"] == "Code*" and n["kind"] == "required" for n in needs)


def test_explain_fix_fallback_text():
    from core import llm
    out = llm.explain_fix([{"title": "Pays* : « FRANCE » → FR", "count": 1}],
                          [{"col": "SIRET*", "kind": "siret", "count": 1}], {})
    assert out["reply"] and ("correction" in out["reply"].lower() or "corrig" in out["reply"].lower())


# -------- réponses "profondes" : contenu du fichier + hors-sujet -------------
def _ctx_with_file():
    imp, hdr, rows = _soc_rows()
    cols = [{"name": c["name"], "required": bool(c.get("required")),
             "coded": bool(c.get("is_code") or c.get("conditional_code"))} for c in imp.columns]
    return {"type": "SOCIETES", "headers": hdr, "rows": rows, "row_count": len(rows),
            "col_count": len(imp.columns), "columns": cols,
            "required": [c["name"] for c in imp.columns if c.get("required")]}


def test_fallback_counts_rows():
    ctx = _ctx_with_file()
    r = llm.answer("combien de lignes dans mon fichier ?", ctx)
    assert str(ctx["row_count"]) in r["reply"]


def test_fallback_lists_required_columns():
    r = llm.answer("quelles sont les colonnes obligatoires", _ctx_with_file())
    assert "Code*" in r["reply"] and "SIRET*" in r["reply"]


def test_fallback_distribution_by_column():
    r = llm.answer("répartition par forme juridique", _ctx_with_file())
    assert "Forme juridique" in r["reply"]


def test_fallback_finds_company_by_code():
    r = llm.answer("montre moi la société SOC028", _ctx_with_file())
    assert "SOC028" in r["reply"]


def test_fallback_rejects_offtopic():
    for q in ["donne-moi une recette de gâteau", "quelle est la capitale de la France ?",
              "qui a gagné le match de foot ?"]:
        r = llm.answer(q, _ctx_with_file())
        assert "spécialisé" in r["reply"] or "ne peux pas" in r["reply"]


def test_fallback_accepts_loose_phrasing():
    # familier / mal orthographié : doit quand même répondre au fond
    r = llm.answer("c koi les colonnes du fichier", _ctx_with_file())
    assert "colonnes" in r["reply"].lower()
