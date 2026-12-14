"""
tests/test_structure.py — Condition 1 (structural pre-check)
============================================================
Column order, column names, and conditional required fields.
Run:  cd import_server && python -m pytest -q
"""
from pathlib import Path

from core import registry, parse_upload, precheck

UPLOADS = Path(__file__).resolve().parent.parent / "data"
IMP = registry.get("2069RCI-IV")
HEADERS = [c["name"] for c in IMP.columns]


def _row():
    """
    A minimally valid row. Filling "Montant des dons" makes a donation line
    exist, which the product then requires Date / Dénomination / Voie / Code
    postal / Commune for (see validation._CONDITIONAL_GROUPS).
    """
    r = [""] * 25
    r[0] = "1000"           # Montant des dons  (the trigger)
    r[1] = "13/01/2024"     # Date de versement
    r[4] = "WWF France"     # Bénéficiaire - Dénomination
    r[8] = "DE LONGCHAMP"   # Bénéficiaire - Voie
    r[10] = "75016"         # Bénéficiaire - Code postal
    r[11] = "PARIS"         # Bénéficiaire - Commune
    return r


# column order / names
def test_corrected_file_passes_precheck():
    p = parse_upload("2069RCI-IV_corrected.csv", (UPLOADS / "2069RCI-IV_corrected.csv").read_bytes())
    rep = precheck(IMP, p.headers, p.rows)
    assert rep["ok"] is True
    assert rep["columns"]["ok"] is True
    assert rep["required_issues"] == []


def test_wrong_order_detected():
    bad = HEADERS[:]
    bad[0], bad[1] = bad[1], bad[0]
    rep = precheck(IMP, bad, [])
    assert rep["ok"] is False
    assert rep["columns"]["order_ok"] is False
    assert rep["columns"]["misordered"][0]["position"] == 1


def test_renamed_column_detected():
    renamed = HEADERS[:]
    renamed[4] = "Beneficiaire Nom"
    rep = precheck(IMP, renamed, [])
    assert rep["ok"] is False
    assert "Bénéficiaire - Dénomination" in rep["columns"]["missing"]
    assert "Beneficiaire Nom" in rep["columns"]["extra"]


def test_missing_column_detected():
    rep = precheck(IMP, HEADERS[:24], [])
    assert rep["ok"] is False
    assert "Valeur de la contrpartie" in rep["columns"]["missing"]


# conditional required (Intermédiaire - N°SIREN ou RNA)
def _idx(name):  # 0-based position of a column by name
    return next(c["col_index"] for c in IMP.columns if c["name"] == name) - 1


def test_intermediaire_siren_triggers_required():
    row = _row()
    row[_idx("Intermédiaire - N°SIREN ou RNA")] = "820567890"   # trigger filled
    row[_idx("Intermédiaire - Dénomination")] = "Don en Confiance"
    row[_idx("Intermédiaire - Voie")] = "Rue de Rivoli"
    row[_idx("Intermédiaire - Code postal")] = "75001"
    # Commune left EMPTY → must be flagged
    rep = precheck(IMP, HEADERS, [row])
    flagged = {(i["col_index"], i["col_name"]) for i in rep["required_issues"]}
    assert (23, "Intermédiaire - Commune") in flagged
    assert rep["ok"] is False


def test_intermediaire_absent_means_not_required():
    row = _row()  # Intermédiaire - N°SIREN ou RNA empty → dependents not required
    rep = precheck(IMP, HEADERS, [row])
    inter_cols = {16, 20, 22, 23}
    flagged = {i["col_index"] for i in rep["required_issues"]}
    assert not (inter_cols & flagged)
    assert rep["ok"] is True


def test_montant_triggers_the_donation_line_fields():
    # Empty row: only "Montant des dons" is unconditionally required.
    rep = precheck(IMP, HEADERS, [[""] * 25])
    assert 1 in {i["col_index"] for i in rep["required_issues"]}

    # Once Montant is filled, the product requires the whole donation line
    # ("… est obligatoire suite à la saisie de(s) champ(s) Montant des dons").
    row = [""] * 25
    row[0] = "1000"
    flagged = {i["col_index"] for i in precheck(IMP, HEADERS, [row])["required_issues"]}
    assert {2, 5, 9, 11, 12} <= flagged
