"""
worker.py — exécuté À L'INTÉRIEUR d'un projet (v1 règles OU v2 LLM).
=====================================================================
L'orchestrateur `bench.py` le lance avec `cwd = <racine du projet>`, donc il
importe le `core` LOCAL de ce projet. Il détecte tout seul la version :
  • si `core.llm_engine` existe  → version "v2-llm"  (validation par le LLM)
  • sinon                        → version "v1-rules" (validation par règles)

Pour chaque fichier de test, il fait EXACTEMENT le même pré-traitement
(parse → réconciliation → mapping → suppression des lignes vides) puis mesure la
validation : temps, anomalies trouvées, et (v2) tokens consommés.

Résultat écrit en JSON dans le chemin passé en 1er argument :
    python worker.py <sortie.json> <fichier1.csv> <fichier2.csv> ...
"""
import json
import os
import sys
import time

# le cwd (= racine du projet) doit primer pour que `core` soit celui du projet
sys.path.insert(0, os.getcwd())

from core import registry, parse_upload, apply_mapping, build_plan as reconcile  # noqa: E402

# --- détection de version -----------------------------------------------------
VERSION = "v1-rules"
MODEL = None
try:
    from core import llm_engine, llm_client   # noqa: E402
    VERSION = "v2-llm"
    MODEL = llm_client.status().get("model")
except Exception:
    from core.validation import validate       # noqa: E402


def _import_type_for(filename: str) -> str:
    base = os.path.basename(filename).upper()
    if base.startswith("2069"):
        return "2069RCI-IV"
    return "SOCIETES"


def _prepare(imp, raw: bytes):
    """Pré-traitement commun aux deux versions → (headers, rows) identiques."""
    p = parse_upload("f.csv", raw)
    plan = reconcile(imp, p.headers)
    mapping = {m["template_index"]: m["file_index"]
               for m in plan["mappings"] if m["status"] == "exact"}
    for ch in plan.get("choices", []):
        mapping[ch["candidates"][0]["template_index"]] = ch["file_index"]
    hdr, rows = apply_mapping(imp, p.headers, p.rows, mapping)
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    return hdr, rows


def _findings_v1(imp, hdr, rows):
    errs = validate(imp, hdr, rows)
    out = [[e["Nom de la colonne"], e.get("kind", "other"),
            str(e.get("value", "")), e["Type"]] for e in errs]
    return out, None


def _findings_v2(imp, hdr, rows):
    llm_client.reset_metrics()
    res = llm_engine.llm_validate(imp, hdr, rows)
    out = [[it["column"], it.get("kind", "other"),
            str(it.get("value", "")), it["severity"]] for it in res["issues"]]
    m = dict(llm_client.METRICS)
    tokens = {"prompt": m["prompt_tokens"], "completion": m["completion_tokens"],
              "total": m["total_tokens"], "calls": m["calls"]}
    return out, tokens


def run_file(filename: str) -> dict:
    typ = _import_type_for(filename)
    imp = registry.get(typ)
    raw = open(os.path.join("data", filename), "rb").read()
    hdr, rows = _prepare(imp, raw)

    t0 = time.perf_counter()
    try:
        if VERSION == "v2-llm":
            findings, tokens = _findings_v2(imp, hdr, rows)
        else:
            findings, tokens = _findings_v1(imp, hdr, rows)
        err = None
    except Exception as e:
        findings, tokens, err = [], None, f"{type(e).__name__}: {e}"
    dt = time.perf_counter() - t0

    return {"file": filename, "type": typ, "rows": len(rows),
            "seconds": round(dt, 3), "findings": findings,
            "tokens": tokens, "error": err}


def main():
    out_path = sys.argv[1]
    files = sys.argv[2:]
    result = {"version": VERSION, "model": MODEL, "files": []}
    for f in files:
        result["files"].append(run_file(f))
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
