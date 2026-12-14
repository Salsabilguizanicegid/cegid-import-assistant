"""
tests/test_corrections.py — automatic + manual correction phases
================================================================
Run:  cd import_server && python -m pytest -q
"""
from core import registry, apply_mapping
from core.validation import validate
from core.corrections import (auto_correct, apply_correction, build_plan,
                              best_code, code_candidates, detect_junk_rows, _role)

IMP = registry.get("2069RCI-IV")
T = [c["name"] for c in IMP.columns]
I_MONTANT = T.index("Montant des dons")
I_DATE = T.index("Date de versement")
I_BTQ = T.index("Bénéficiaire - Type de voie")
I_FORME = T.index("Bénéficiaire - Forme juridique")
I_NO = T.index("Bénéficiaire  N° de voie")


def _row(over=None):
    r = [""] * len(T)
    r[I_MONTANT] = "1000"
    r[I_DATE] = "13/01/2024"
    r[T.index("Bénéficiaire - Dénomination")] = "WWF France"
    r[T.index("Bénéficiaire - Voie")] = "DE LONGCHAMP"
    r[T.index("Bénéficiaire - Code postal")] = "75016"
    r[T.index("Bénéficiaire - Commune")] = "PARIS"
    r[I_FORME] = "ASS"
    for k, v in (over or {}).items():
        r[k] = v
    return r


# ---- role grouping: bénéficiaire + intermédiaire handled together ----------

def test_role_strips_the_side_prefix():
    assert _role("Bénéficiaire - Type de voie") == "Type de voie"
    assert _role("Intermédiaire - Type de voie") == "Type de voie"


def test_type_de_voie_groups_both_columns():
    i_int = T.index("Intermédiaire - Type de voie")
    rows = [_row({I_BTQ: "RUE", i_int: "AVENUE"})]
    plan = build_plan(IMP, validate(IMP, T, rows), only="manual")
    g = next(x for x in plan["groups"] if x["role"] == "Type de voie")
    # a single card covers BOTH Bénéficiaire and Intermédiaire Type de voie
    assert set(g["cols"]) == {I_BTQ, i_int}


# ---- legal-form → code (context) -------------------------------------------

def test_legal_form_maps_to_best_code():
    tbl = registry.tables
    assert best_code("Association", "formes", tbl)[0] == "ASS"
    assert best_code("Fondation reconnue d'utilité publique", "formes", tbl)[0] == "FDT"
    assert best_code("Association déclarée d'insertion par l'économie", "formes", tbl)[0] == "ADE"


def test_small_code_table_lists_every_valid_code():
    cands = code_candidates("RUE", "btq", registry.tables)
    assert {c["code"] for c in cands} == {"B", "T", "Q"}


# ---- the automatic phase ----------------------------------------------------

def test_auto_fixes_everything_except_type_de_voie():
    rows = [
        _row({I_MONTANT: "1 000 €", I_FORME: "Association", I_BTQ: "RUE", I_NO: "14-16"}),
        _row({I_MONTANT: "2 500 €", I_FORME: "Fondation reconnue d'utilité publique",
              I_BTQ: "AVENUE", I_NO: "25-28"}),
    ]
    new, summary, manual = auto_correct(IMP, T, rows)
    # amounts normalised, forms coded, street numbers reduced
    assert new[0][I_MONTANT] == "1000"
    assert new[0][I_FORME] == "ASS" and new[1][I_FORME] == "FDT"
    assert new[0][I_NO] == "14" and new[1][I_NO] == "25"
    # a structured summary was produced
    assert summary and any("Forme" in s["title"] for s in summary)
    # only Type de voie remains, as a manual choice
    roles = {g["role"] for g in manual["groups"]}
    assert roles == {"Type de voie"}


def test_auto_drops_totals_row():
    total = [""] * len(T)
    total[I_DATE] = "TOTAL (2 lignes)"
    rows = [_row(), _row(), total]
    junk = detect_junk_rows(IMP, T, rows)
    assert [j["row"] for j in junk] == [2]
    new, summary, _ = auto_correct(IMP, T, rows)
    assert len(new) == 2
    assert any("supprim" in x["title"].lower() for x in summary)


# ---- manual choice application (applies to both columns) --------------------

def test_choice_clear_applies_to_both_sides():
    i_int = T.index("Intermédiaire - Type de voie")
    rows = [_row({I_BTQ: "RUE", i_int: "RUE"})]
    out = apply_correction(IMP, T, rows, {"cols": [I_BTQ, i_int], "strategy": "clear", "value": "RUE"})
    assert out[0][I_BTQ] == "" and out[0][i_int] == ""


def test_choice_set_code():
    rows = [_row({I_BTQ: "RUE"})]
    out = apply_correction(IMP, T, rows, {"cols": [I_BTQ], "strategy": "set_code",
                                          "value": "RUE", "new_value": "B"})
    assert out[0][I_BTQ] == "B"


def test_full_flow_reaches_clean():
    rows = [_row({I_MONTANT: "1 000 €", I_FORME: "Association", I_BTQ: "RUE", I_NO: "14-16"})]
    new, _, manual = auto_correct(IMP, T, rows)
    for g in manual["groups"]:
        for v in g["values"]:
            new = apply_correction(IMP, T, new, {"cols": g["cols"], "strategy": "clear", "value": v["value"]})
    assert [e for e in validate(IMP, T, new) if e["Type"] == "Erreur"] == []
