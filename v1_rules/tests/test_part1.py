"""
tests/test_part1.py — Part 1 (steps 1-6) coverage
=================================================
Run:  cd import_server && python -m pytest -q
"""
from pathlib import Path

import pytest

from core import parse_upload, registry, ParserError
from core.schemas import empty_template_table, full_schema

# Bundled sample files live in the project's data/ folder (portable, no
# absolute paths). tests/ is one level below the project root.
UPLOADS = Path(__file__).resolve().parent.parent / "data"


# step 2: list
def test_list_contains_2069():
    types = [i.type for i in registry.list()]
    assert "2069RCI-IV" in types


# step 3: resolve / search
def test_resolve_exact_by_type():
    r = registry.resolve("2069RCI-IV")
    assert r.status == "exact" and r.match.type == "2069RCI-IV"


def test_resolve_exact_case_insensitive():
    assert registry.resolve("2069rci-iv").status == "exact"


def test_resolve_exact_by_label():
    r = registry.resolve("MECENAT - Liste des bénéficiaires finaux")
    assert r.status == "exact"


def test_resolve_fuzzy_offers_candidates():
    # a wrong-but-related wording should surface 2069RCI-IV as a candidate
    r = registry.resolve("mecenat beneficiaires")
    assert r.status in ("exact", "ambiguous")
    cand_types = [c.type for c in (r.candidates or ([r.match] if r.match else []))]
    assert "2069RCI-IV" in cand_types


def test_resolve_garbage_is_none():
    assert registry.resolve("zzz qwerty 9999").status == "none"


def test_resolve_chat_sentence_dons():
    # "I want to import donations to associations" → should reach 2069RCI-IV
    r = registry.resolve("je veux importer les dons aux associations")
    top = r.match.type if r.status == "exact" else (r.candidates[0].type if r.candidates else None)
    assert top == "2069RCI-IV"


def test_resolve_chat_sentence_balance_ambiguous():
    # mono vs multi are both plausible → chatbot should disambiguate
    r = registry.resolve("je veux importer une balance comptable")
    assert r.status == "ambiguous"
    assert {"BALANCE-MONO", "BALANCE-MULTI"} <= {c.type for c in r.candidates}


def test_resolve_ecritures_sentence():
    r = registry.resolve("les écritures du journal")
    top = r.match.type if r.status == "exact" else r.candidates[0].type
    assert top == "ECRITURES"


def test_search_ranks_2069_first_for_relevant_query():
    res = registry.search("mécénat dons bénéficiaires", limit=5)
    assert res and res[0].type == "2069RCI-IV"


# steps 4-5: schema + empty template table
def test_empty_template_table_shape():
    imp = registry.get("2069RCI-IV")
    t = empty_template_table(imp)
    assert t["col_count"] == 25
    assert len(t["headers"]) == 25
    assert t["rows"] == []                      # empty, as required at step 5
    assert len(t["blank_row"]) == 25
    assert "Montant des dons" in t["required_columns"]


def test_full_schema_embeds_template():
    s = full_schema(registry.get("2069RCI-IV"))
    assert s["type"] == "2069RCI-IV"
    assert "template_table" in s and s["template_table"]["rows"] == []


# step 6: parsing the upload
def test_parse_template_csv_headers():
    parsed = parse_upload("2069RCI-IV.csv", (UPLOADS / "2069RCI-IV.csv").read_bytes())
    assert parsed.form_id == "#2069RCI-IV"
    assert len(parsed.headers) == 25
    assert parsed.row_count == 0                # template file = headers only


def test_parse_corrected_csv_has_rows():
    parsed = parse_upload("2069RCI-IV_corrected.csv",
                          (UPLOADS / "2069RCI-IV_corrected.csv").read_bytes())
    assert parsed.row_count >= 1
    assert len(parsed.headers) == 25


def test_parse_handles_latin1_errors_file():
    # the "with errors" file is not UTF-8 — encoding ladder must cope
    parsed = parse_upload("2069RCI-IV_With_errors.csv",
                          (UPLOADS / "2069RCI-IV_With_errors.csv").read_bytes())
    assert parsed.row_count >= 1


def test_parse_bad_bytes_does_not_crash():
    parsed = parse_upload("x.csv", b"#2069RCI-IV\nA;B;C\n1;2;3")
    assert parsed.headers == ["A", "B", "C"]


# the upload gate (step 6 is blocked until template shown)
def test_upload_gate_blocks_then_allows():
    from chatbot_part1 import Part1Chatbot
    cb = Part1Chatbot()
    assert registry.resolve("2069RCI-IV").status == "exact"
    cb.chosen = registry.get("2069RCI-IV")
    # gate closed → upload refused
    assert cb.accept_upload("2069RCI-IV.csv", b"#2069RCI-IV\nA;B\n1;2") is None
    # show template → gate opens
    cb.show_template()
    parsed = cb.accept_upload("2069RCI-IV.csv",
                              (UPLOADS / "2069RCI-IV.csv").read_bytes())
    assert parsed is not None


def test_csv_accepts_comma_delimiter():
    from core import parse_upload
    semi = "#2069RCI-IV\nA;B;C\n1;2;3\n"
    comma = "#2069RCI-IV\nA,B,C\n1,2,3\n"
    ps = parse_upload("s.csv", semi.encode("utf-8"))
    pc = parse_upload("c.csv", comma.encode("utf-8"))
    assert ps.headers == pc.headers == ["A", "B", "C"]
    assert ps.rows == pc.rows == [["1", "2", "3"]]
