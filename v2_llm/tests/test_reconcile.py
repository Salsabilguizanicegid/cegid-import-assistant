"""
tests/test_reconcile.py — column reconciliation (upload step)
=============================================================
Run:  cd import_server && python -m pytest -q
"""
from core import registry, build_plan, apply_mapping

IMP = registry.get("2069RCI-IV")
T = [c["name"] for c in IMP.columns]


def test_exact_and_ordered_is_auto_ok():
    plan = build_plan(IMP, T)
    assert plan["auto_ok"] is True
    assert plan["order_ok"] is True
    assert plan["choices"] == [] and plan["extra"] == []


def test_swapped_order_detected_not_auto():
    swapped = T[:]
    swapped[0], swapped[1] = swapped[1], swapped[0]
    plan = build_plan(IMP, swapped)
    assert plan["order_ok"] is False
    assert plan["choices"] == []            # names still exact, only order differs
    assert all(m["status"] == "exact" for m in plan["mappings"])


def test_renamed_column_offers_candidates():
    renamed = T[:]
    renamed[0] = "Montant du don"           # close to "Montant des dons"
    plan = build_plan(IMP, renamed)
    assert len(plan["choices"]) == 1
    ch = plan["choices"][0]
    assert ch["file_col"] == "Montant du don"
    cand_names = [c["template_col"] for c in ch["candidates"]]
    assert "Montant des dons" in cand_names
    assert ch["candidates"][0]["template_col"] == "Montant des dons"  # best first


def test_ambiguous_beneficiaire_lists_several():
    # a generic "Bénéficiaire" should offer several beneficiary columns to pick
    renamed = T[:]
    i_den = T.index("Bénéficiaire - Dénomination")
    i_comp = T.index("Bénéficiaire - Complément de dénomination")
    renamed[i_den] = "Bénéficiaire"
    renamed[i_comp] = "Complément du bénéficiaire"
    plan = build_plan(IMP, renamed)
    benef = next(c for c in plan["choices"] if c["file_col"] == "Bénéficiaire")
    cand_names = [c["template_col"] for c in benef["candidates"]]
    assert "Bénéficiaire - Dénomination" in cand_names
    assert "Bénéficiaire - Complément de dénomination" in cand_names
    assert len(cand_names) >= 2             # a real choice, not a single guess


def test_unknown_column_is_extra():
    bad = T[:]
    bad[4] = "ZZZ Colonne Sans Rapport 123"
    plan = build_plan(IMP, bad)
    assert any(m["file_col"] == "ZZZ Colonne Sans Rapport 123" for m in plan["extra"])


def test_apply_mapping_reorders_rows():
    swapped = T[:]
    swapped[0], swapped[1] = swapped[1], swapped[0]
    plan = build_plan(IMP, swapped)
    mapping = {m["template_index"]: m["file_index"] for m in plan["mappings"]}
    row = ["13/01/2024", "1000"] + [""] * 23   # file order: Date, Montant, ...
    headers, new_rows = apply_mapping(IMP, swapped, [row], mapping)
    assert headers[0] == "Montant des dons"
    assert new_rows[0][0] == "1000"            # Montant restored to column 1
    assert new_rows[0][1] == "13/01/2024"      # Date in column 2


def test_apply_mapping_fills_missing_empty():
    bad = T[:24]                               # last column absent
    plan = build_plan(IMP, bad)
    mapping = {m["template_index"]: m["file_index"] for m in plan["mappings"] if m["status"] == "exact"}
    headers, new_rows = apply_mapping(IMP, bad, [["x"] * 24], mapping)
    assert len(headers) == 25
    assert new_rows[0][24] == ""               # missing column filled empty
