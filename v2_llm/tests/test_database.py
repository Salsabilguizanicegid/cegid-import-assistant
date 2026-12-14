"""
tests/test_database.py — F8b simulated database (compare / commit / no-dup)
"""
from core import registry
from core import database as db

IMP = "SOCIETES"
T = [c["name"] for c in registry.get(IMP).columns]
I = {n: T.index(n) for n in ["Code*", "Raison sociale", "SIRET*", "Pays*", "Référentiel*", "Adresse-ville"]}


def _row(code, siret, ville="PARIS"):
    r = [""] * len(T)
    r[I["Code*"]] = code; r[I["Raison sociale"]] = "D" + code
    r[I["SIRET*"]] = siret; r[I["Pays*"]] = "FR"; r[I["Référentiel*"]] = "IS-DC"
    r[I["Adresse-ville"]] = ville
    return r


def setup_function():
    db.reset(IMP)


def teardown_function():
    db.reset(IMP)


def test_empty_db_all_new():
    rows = [_row("A1", "52912345600012"), _row("A2", "53898765400026")]
    comp = db.compare(IMP, T, rows)
    assert [c["state"] for c in comp] == ["new", "new"]


def test_commit_then_identical():
    rows = [_row("A1", "52912345600012")]
    s = db.commit(IMP, T, rows)
    assert s["added"] == 1 and s["updated"] == 0 and s["db_size"] == 1
    comp = db.compare(IMP, T, rows)
    assert comp[0]["state"] == "identical" and comp[0]["diffs"] == []


def test_changed_lists_exact_field_diff():
    db.commit(IMP, T, [_row("A1", "52912345600012", "PARIS")])
    comp = db.compare(IMP, T, [_row("A1", "52912345600012", "LYON")])
    assert comp[0]["state"] == "changed"
    fields = {(d["field"], d["old"], d["new"]) for d in comp[0]["diffs"]}
    assert ("Adresse-ville", "PARIS", "LYON") in fields


def test_commit_overwrites_no_history_and_no_dup():
    db.commit(IMP, T, [_row("A1", "52912345600012", "PARIS")])
    db.commit(IMP, T, [_row("A1", "52912345600012", "LYON")])   # overwrite
    stored = db.load(IMP)
    assert len(stored) == 1                                     # no duplication
    key = "52912345600012"
    assert stored[key]["Adresse-ville"] == "LYON"              # latest wins, no history


def test_siret_spaces_same_entity():
    db.commit(IMP, T, [_row("A1", "52912345600012")])
    comp = db.compare(IMP, T, [_row("A1", "529 123 456 00012")])   # spaced SIRET, same key
    assert comp[0]["state"] == "identical"


def test_records_for_lookup():
    db.commit(IMP, T, [_row("A1", "52912345600012")])
    recs = db.records_for(IMP, ["52912345600012", "00000000000000"])
    assert recs["52912345600012"] and recs["00000000000000"] is None


def test_timestamps_and_all_records():
    import time as _t
    db.commit(IMP, T, [_row("A1", "52912345600012", "PARIS")])
    rec1 = db.load(IMP)["52912345600012"]
    assert rec1["_created_at"] and rec1["_updated_at"]
    created = rec1["_created_at"]
    _t.sleep(1)
    db.commit(IMP, T, [_row("A1", "52912345600012", "LYON")])   # overwrite
    rec2 = db.load(IMP)["52912345600012"]
    assert rec2["_created_at"] == created                        # creation date kept
    assert rec2["_updated_at"] >= created                        # last-import refreshed
    allr = db.all_records(IMP)
    assert allr and "_key" in allr[0] and "_updated_at" in allr[0]


def test_timestamps_not_counted_as_field_change():
    # meta timestamps must never make an otherwise-identical row look "changed"
    db.commit(IMP, T, [_row("A1", "52912345600012", "PARIS")])
    comp = db.compare(IMP, T, [_row("A1", "52912345600012", "PARIS")])
    assert comp[0]["state"] == "identical" and comp[0]["diffs"] == []


def test_mixed_v2_scenario():
    # v1: two entities stored; v2: one identical, one changed, one new
    db.commit(IMP, T, [_row("A1", "52912345600012", "PARIS"),
                       _row("A2", "53898765400026", "PARIS")])
    v2 = [_row("A1", "52912345600012", "PARIS"),        # identical
          _row("A2", "53898765400026", "MARSEILLE"),    # changed
          _row("A3", "54745678900031", "NICE")]         # new
    comp = db.compare(IMP, T, v2)
    states = [c["state"] for c in comp]
    assert states == ["identical", "changed", "new"]
    # commit only changed + new (deselect identical)
    s = db.commit(IMP, T, [v2[1], v2[2]])
    assert s["added"] == 1 and s["updated"] == 1 and s["db_size"] == 3
