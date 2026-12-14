"""
tests/test_assistant.py — routeur conversationnel qui AGIT sur le fichier.

On force le mode secours (pas d'appel réseau) pour tester le classifieur FR et
les exécuteurs de façon déterministe.
"""
import pytest
from core import registry, parse_upload, apply_mapping, build_plan as reconcile
from core import assistant as A
from core import llm


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    # force le classifieur de secours : pas d'appel LLM pendant les tests
    monkeypatch.setattr(llm, "available", lambda: False)


@pytest.fixture
def file_state():
    imp = registry.get("SOCIETES")
    p = parse_upload("c.csv", open("data/SOCIETES_complexe.csv", "rb").read())
    plan = reconcile(imp, p.headers)
    mp = {m["template_index"]: m["file_index"] for m in plan["mappings"] if m["status"] == "exact"}
    for ch in plan.get("choices", []):
        mp[ch["candidates"][0]["template_index"]] = ch["file_index"]
    hdr, rows = apply_mapping(imp, p.headers, p.rows, mp)
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    return imp, hdr, rows


def test_diagnostic_detecte_les_erreurs(file_state):
    imp, hdr, rows = file_state
    r = A.handle(imp, hdr, rows, "Mon fichier est-il prêt à importer ?")
    assert r["intent"] == "diagnostic"
    assert r["error_count"] > 0
    assert "importable" in r["reply"].lower()


def test_interrogation_pays(file_state):
    imp, hdr, rows = file_state
    r = A.handle(imp, hdr, rows, "Combien de sociétés françaises et étrangères ?")
    assert r["intent"] == "interrogation"
    assert "française" in r["reply"]


def test_edition_ville(file_state):
    imp, hdr, rows = file_state
    ic = hdr.index("Code*")
    code = next(rows[i][ic] for i in range(len(rows)) if rows[i][ic].strip())
    r = A.handle(imp, hdr, rows, f"Pour la société {code}, mets la ville à Lyon")
    assert r["intent"] == "edition"
    assert r["changed"] is True
    assert any(c["col_name"] == "Adresse-ville" and c["new"] == "Lyon" for c in r["before_after"])


def test_edition_siret_normalise(file_state):
    imp, hdr, rows = file_state
    ic = hdr.index("Code*")
    code = next(rows[i][ic] for i in range(len(rows)) if rows[i][ic].strip())
    r = A.handle(imp, hdr, rows, f"Le SIRET de la société {code} est 404 833 048 00022")
    assert r["changed"] is True
    ba = [c for c in r["before_after"] if c["col_name"] == "SIRET*"][0]
    assert ba["new"] == "40483304800022"          # espaces retirés


def test_correction_masse_rapport_3_categories(file_state):
    imp, hdr, rows = file_state
    r = A.handle(imp, hdr, rows, "Corrige tout ce que tu peux et fais-moi un rapport")
    assert r["intent"] == "correction_masse"
    rep = r["report"]
    assert set(rep) == {"corrige", "a_valider", "impossible"}
    assert len(rep["corrige"]) >= 1                # au moins une correction auto
    assert r["manual_plan"] is not None


def test_edition_societe_introuvable(file_state):
    imp, hdr, rows = file_state
    r = A.handle(imp, hdr, rows, "Pour la société ZZ9999, mets la ville à Lyon")
    assert r["changed"] is False
    assert "trouv" in r["reply"].lower()           # « je n'ai pas trouvé … »
