"""
tests/test_societes.py — SOCIETES import type (schema, SIRET, Pays, full flow)
=============================================================================
Run:  cd import_server && python -m pytest -q
"""
from core import registry, parse_upload, apply_mapping, build_plan as reconcile
from core.validation import validate
from core.corrections import auto_correct, apply_correction

IMP = registry.get("SOCIETES")
T = [c["name"] for c in IMP.columns]
I_CODE = T.index("Code*")
I_SIRET = T.index("SIRET*")
I_PAYS = T.index("Pays*")


def _errs(headers, rows):
    e = validate(IMP, headers, rows)
    return (sum(1 for x in e if x["Type"] == "Erreur"),
            sum(1 for x in e if x["Type"] == "Avertissement"), e)


# --- schema -----------------------------------------------------------------
def test_schema_loads_59_cols():
    assert IMP.type == "SOCIETES"
    assert len(IMP.columns) == 59
    required = {c["name"] for c in IMP.columns if c.get("required")}
    assert required == {"Code*", "Raison sociale", "SIRET*", "Pays*", "Référentiel*"}


def test_valid_file_zero_errors():
    p = parse_upload("v.csv", open("data/SOCIETES_Valid.csv", "rb").read())
    e, w, _ = _errs(p.headers, p.rows)
    assert (e, w) == (0, 0)


# --- SIRET rules ------------------------------------------------------------
def _base_row():
    r = [""] * 59
    r[I_CODE] = "SOC001"
    r[T.index("Raison sociale")] = "DEMO"
    r[I_SIRET] = "52912345600012"    # Luhn-valid
    r[I_PAYS] = "FR"
    r[T.index("Référentiel*")] = "IS-DC"
    return r


def test_siret_text_is_error():
    r = _base_row(); r[I_SIRET] = "N/A"
    _, _, e = _errs(T, [r])
    assert any(x.get("kind") == "siret" for x in e)


def test_siret_spaces_is_warning_and_autonormalised():
    r = _base_row(); r[I_SIRET] = "529 123 456 00012"
    err, warn, e = _errs(T, [r])
    assert err == 0 and warn == 1
    assert any(x.get("kind") == "format" for x in e)
    new, summary, _ = auto_correct(IMP, T, [r])
    assert new[0][I_SIRET] == "52912345600012"


def test_bad_luhn_is_error():
    r = _base_row(); r[I_SIRET] = "52912345600011"   # broken check digit
    _, _, e = _errs(T, [r])
    assert any(x.get("kind") == "siret" for x in e)


# --- Pays coded → manual choice ---------------------------------------------
def test_pays_label_is_code_error_with_candidate_FR():
    r = _base_row(); r[I_PAYS] = "FRANCE"
    _, _, e = _errs(T, [r])
    assert any(x.get("kind") == "code" and x["Nom de la colonne"] == "Pays*" for x in e)
    _, _, manual = auto_correct(IMP, T, [r])
    pays = [g for g in manual["groups"] if g["col_name"] == "Pays*"]
    assert pays and pays[0]["values"][0]["candidates"][0]["code"] == "FR"


# --- empty required ---------------------------------------------------------
def test_empty_code_is_required_error():
    r = _base_row(); r[I_CODE] = ""
    _, _, e = _errs(T, [r])
    assert any(x.get("kind") == "required" and x["Nom de la colonne"] == "Code*" for x in e)


def test_missing_code_filled_manually_resolves_error():
    # per PM: the Code is a client-defined business key → entered manually, not generated
    r = _base_row(); r[I_CODE] = ""
    new = apply_correction(IMP, T, [r], {"cells": [[0, I_CODE]],
                                         "strategy": "set_value", "new_value": "CLIENT-01"})
    assert new[0][I_CODE] == "CLIENT-01"
    e, w, _ = _errs(T, new)
    assert (e, w) == (0, 0)


# --- marker line skipped, junk removed --------------------------------------
def test_marker_line_is_skipped():
    p = parse_upload("m.csv", open("data/SOCIETES_complexe.csv", "rb").read())
    assert p.form_id == "#SOCIETES"
    assert len(p.headers) == 59


# --- complex file reaches a clean state via the two-phase flow --------------
def test_complex_flow_reaches_clean():
    p = parse_upload("c.csv", open("data/SOCIETES_complexe.csv", "rb").read())
    plan = reconcile(IMP, p.headers)
    mapping = {m["template_index"]: m["file_index"]
               for m in plan["mappings"] if m["status"] == "exact"}
    for ch in plan.get("choices", []):
        mapping[ch["candidates"][0]["template_index"]] = ch["file_index"]
    hdr, rows = apply_mapping(IMP, p.headers, p.rows, mapping)
    rows = [r for r in rows if any(str(c).strip() for c in r)]

    new, summary, manual = auto_correct(IMP, hdr, rows)
    from core.corrections import build_plan
    # coded values with a candidate → best code; everything else unfixable → drop the row.
    # Re-plan after each change so indices stay fresh (as the UI does).
    while True:
        errs = validate(IMP, hdr, new)
        pl = build_plan(IMP, errs, only="manual")
        if not pl["groups"]:
            break
        acted = False
        for g in pl["groups"]:
            for v in g["values"]:
                if v.get("candidates"):
                    new = apply_correction(IMP, hdr, new,
                        {"cols": g["cols"], "strategy": "set_code",
                         "value": v["value"], "new_value": v["candidates"][0]["code"]})
                    acted = True
                    break
            if acted:
                break
        if acted:
            continue
        # no candidate anywhere → delete the first offending row
        v = pl["groups"][0]["values"][0]
        new = apply_correction(IMP, hdr, new, {"strategy": "delete_rows", "rows": v["rows"]})

    e, w, _ = _errs(hdr, new)
    assert (e, w) == (0, 0)
    assert len(new) > 0


# === F8a-2 : APE / NAF conditional validation ===============================
I_REF = T.index("Référentiel*")
I_APE = T.index("APE")


def _row_ape(ref, ape):
    r = _base_row()
    r[I_REF] = ref
    r[I_APE] = ape
    return r


def test_naf_reference_loaded_as_static_file_with_732_codes():
    assert "naf_ape" in registry.tables
    assert len(registry.tables["naf_ape"]) == 732        # official NAF rév.2 count
    assert registry.tables["naf_ape"].get("6201Z")       # a known real code


def test_ape_skipped_when_tva_au_absent():
    # no TVA-AU in Référentiel* → APE not validated, even if it's nonsense/empty
    for ape in ("6201Z", "", "NOT-A-CODE"):
        e, w, errs = _errs(T, [_row_ape("IS-DC", ape)])
        assert not any(x["Nom de la colonne"] == "APE" for x in errs)


def test_ape_valid_passes_when_tva_au_present():
    e, w, errs = _errs(T, [_row_ape("IS-DC,TVA-AU", "6201Z")])
    assert not any(x["Nom de la colonne"] == "APE" for x in errs)


def test_ape_invalid_is_code_error_when_tva_au_present():
    _, _, errs = _errs(T, [_row_ape("TVA-AU", "9999Z")])
    ape = [x for x in errs if x["Nom de la colonne"] == "APE"]
    assert ape and ape[0].get("kind") == "code"          # reuses invalid-code logic


def test_ape_typo_gets_naf_candidate():
    # an invalid APE can be corrected (not just dropped): a close code is suggested
    from core.corrections import naf_candidates
    cands = naf_candidates("6201A", registry.tables, n=3)
    assert cands and cands[0]["code"] == "6201Z"         # shares the 6201 prefix


def test_ape_format_is_autonormalised():
    # "62.01Z" / "6201z" are just formatting → warning, fixed automatically
    err, warn, e = _errs(T, [_row_ape("TVA-AU", "62.01Z")])
    assert err == 0 and warn == 1 and e[0].get("kind") == "format"
    new, _, _ = auto_correct(IMP, T, [_row_ape("TVA-AU", "62.01Z")])
    assert new[0][I_APE] == "6201Z"
    e2, w2, _ = _errs(T, new)
    assert (e2, w2) == (0, 0)


def test_ape_empty_is_required_error_when_tva_au_present():
    _, _, errs = _errs(T, [_row_ape("IS-DC, TVA-AU", "")])
    ape = [x for x in errs if x["Nom de la colonne"] == "APE"]
    assert ape and ape[0].get("kind") == "required"


# === F8a-3 : full validation suite for Sociétés =============================
def test_clean_file_passes():
    p = parse_upload("c.csv", open("data/SOCIETES_correct.csv", "rb").read())
    e, w, _ = _errs(p.headers, [r for r in p.rows if any(str(c).strip() for c in r)])
    assert (e, w) == (0, 0)


def test_common_errors_are_classified():
    # a file with the typical mistakes surfaces the expected error kinds
    p = parse_upload("x.csv", open("data/SOCIETES_complexe.csv", "rb").read())
    from core import apply_mapping, build_plan as reconcile
    plan = reconcile(IMP, p.headers)
    mapping = {m["template_index"]: m["file_index"]
               for m in plan["mappings"] if m["status"] == "exact"}
    for ch in plan.get("choices", []):
        mapping[ch["candidates"][0]["template_index"]] = ch["file_index"]
    hdr, rows = apply_mapping(IMP, p.headers, p.rows, mapping)
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    kinds = {x.get("kind") for x in validate(IMP, hdr, rows)}
    assert {"format", "code", "required", "siret"} <= kinds   # all present

