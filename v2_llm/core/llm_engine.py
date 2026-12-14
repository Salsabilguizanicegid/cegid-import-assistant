"""
core/llm_engine.py — le "cerveau" de la version tout-LLM (v2)
=============================================================

Remplace les règles Python (validation, correction, comparaison) par des appels
au LLM. Chaque fonction renvoie exactement les mêmes structures que la version
"règles", pour que la MÊME interface web fonctionne sans modification.

Découpage :
  • llm_validate(...)   → liste d'anomalies (erreurs/avertissements) décidées par le LLM
  • plan_from_issues(...) → regroupe en: corrections auto + choix manuels (plumbing)
  • apply_action(...)   → applique une action (mécanique : poser/vider/supprimer)
  • llm_compare(...)    → classe chaque ligne vs base : new / changed / identical

Le LLM décide ; Python ne fait que de la plomberie (indices, regroupements,
application mécanique d'une valeur choisie).
"""
from __future__ import annotations

import json

from .registry import registry
from . import llm_client as L


# ------------------------------------------------------------- contexte prompt
def _schema_brief(imp) -> str:
    lines = []
    for c in imp.columns:
        bits = [c["name"], c.get("type", "Texte")]
        if c.get("required"):
            bits.append("OBLIGATOIRE")
        if c.get("max_len"):
            bits.append(f"max {c['max_len']}")
        if c.get("is_code") and c.get("ref_table"):
            bits.append(f"code∈{c['ref_table']}")
        if c.get("conditional_code"):
            cc = c["conditional_code"]
            bits.append(f"code∈{cc['ref_table']} SI « {cc['trigger_value']} » ∈ {cc['trigger_col']}")
        if c.get("remarques"):
            bits.append("— " + c["remarques"])
        lines.append(f"{c['col_index']:>2}. " + " · ".join(bits))
    return "\n".join(lines)


def _tables_brief(imp) -> str:
    tables = registry.tables
    used = []
    for c in imp.columns:
        rt = c.get("ref_table") or (c.get("conditional_code") or {}).get("ref_table")
        if rt and rt not in used:
            used.append(rt)
    out = []
    for rt in used:
        t = tables.get(rt, {})
        if not t:
            continue
        if len(t) <= 320:                    # table courte → on donne code=libellé (ancrage fort)
            pairs = ", ".join(f"{k}={v}" for k, v in list(t.items())[:320])
            out.append(f"Table « {rt} » (codes valides) : {pairs}")
        else:                                # table énorme (ex. NAF 732) → connaissance du modèle
            out.append(f"Table « {rt} » : nomenclature standard de ~{len(t)} codes "
                       f"(format court type 6201Z). Utilise ta connaissance ; "
                       f"ne signale un code que s'il est manifestement inexistant.")
    return "\n".join(out)


# ------------------------------------------------- faits déterministes (Python)
# Un LLM NE SAIT PAS calculer une clé de Luhn ni vérifier de façon fiable
# l'appartenance exacte à une table de codes. On calcule donc ces faits en Python
# et on les fournit au modèle comme vérité de base (grounding), pour qu'il ne les
# devine plus. Le LLM garde la décision (sévérité, code proposé, explication).
def _luhn_ok(digits: str) -> bool:
    tot = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        tot += d
    return tot % 10 == 0


def _siret_fact(raw: str) -> str:
    v = (raw or "").strip()
    if v == "":
        return "vide"
    if any(ch.isalpha() for ch in v):
        return "contient des lettres → INVALIDE (non corrigeable)"
    digits = "".join(ch for ch in v if ch.isdigit())
    if len(digits) != 14:
        return f"{len(digits)} chiffres au lieu de 14 → INVALIDE (non corrigeable)"
    if not _luhn_ok(digits):
        return "14 chiffres mais clé de Luhn FAUSSE → INVALIDE (non corrigeable)"
    if digits != v:
        return f"VALIDE après nettoyage des espaces/ponctuation → suggestion={digits}"
    return "VALIDE — ne rien signaler"


def _code_fact(value: str, table: dict) -> str:
    v = (value or "").strip()
    if v == "":
        return "vide"
    if v in table:
        return "code valide — ne rien signaler"
    up = v.upper()
    for code in table:
        if code.upper() == up:
            return f"déjà un code valide (={code}) — ne rien signaler"
    return "PAS un code valide → à mapper vers le bon code"


def _deterministic_facts(imp, headers: list[str], rows: list[list[str]]) -> str:
    """Construit le bloc de faits objectifs (Luhn, longueur, appartenance table)
    que le LLM doit croire sans recalculer. Compact pour limiter les tokens."""
    idx = {h: i for i, h in enumerate(headers)}
    blocks = []
    for c in imp.columns:
        name = c["name"]
        if name not in idx:
            continue
        ci = idx[name]

        # --- colonnes SIRET : fait par ligne (le LLM ne peut pas calculer Luhn)
        if str(c.get("type", "")).upper() == "SIRET":
            lines = []
            for r, row in enumerate(rows):
                val = row[ci] if ci < len(row) else ""
                if str(val).strip() == "":
                    continue
                lines.append(f"  ligne {r} « {val} » : {_siret_fact(str(val))}")
            if lines:
                blocks.append(f"SIRET — colonne « {name} » :\n" + "\n".join(lines))

        # --- colonnes à code (Pays, Forme, Type de voie, APE conditionnel…)
        cond = c.get("conditional_code")
        rt = c.get("ref_table") or (cond or {}).get("ref_table")
        if rt:
            table = registry.tables.get(rt, {})
            if table:
                # colonne conditionnelle (ex. APE) : on ne contrôle QUE les lignes
                # où le déclencheur est présent (ex. « TVA-AU » dans le Référentiel).
                tci, tval = None, ""
                if cond:
                    tci = idx.get(cond.get("trigger_col", ""))
                    tval = str(cond.get("trigger_value", "")).upper()

                def _active(row):
                    if tci is None:
                        return True
                    cell = str(row[tci]).upper() if tci < len(row) else ""
                    return tval in cell

                seen = {}
                for row in rows:
                    if not _active(row):
                        continue
                    val = str(row[ci]).strip() if ci < len(row) else ""
                    if val == "" or val in seen:
                        continue
                    seen[val] = _code_fact(val, table)
                bad = [f"  « {v} » : {f}" for v, f in seen.items() if "PAS un code" in f]
                if bad:
                    cnote = f" — contrôlé seulement si « {cond['trigger_value']} » ∈ {cond['trigger_col']}" if cond else ""
                    blocks.append(f"CODES — colonne « {name} » (table {rt}){cnote} :\n" + "\n".join(bad))
    if not blocks:
        return ""
    return ("FAITS DÉTERMINISTES — déjà calculés en Python, fais-y TOTALEMENT "
            "CONFIANCE. Ne recalcule JAMAIS la clé de Luhn ni l'appartenance à une "
            "table toi-même ; utilise uniquement ces faits :\n" + "\n".join(blocks))


_RULES_HINT = (
    "Conventions de contrôle :\n"
    "- SIRET : fie-toi EXCLUSIVEMENT aux FAITS DÉTERMINISTES ci-dessus pour savoir "
    "si un SIRET est valide. « VALIDE — ne rien signaler » = n'émets AUCUNE anomalie. "
    "« VALIDE après nettoyage » → AVERTISSEMENT 'format' auto-corrigeable (suggestion "
    "= les chiffres fournis). « INVALIDE » → ERREUR 'siret' non auto-corrigeable.\n"
    "- Montant/numérique avec € ou espaces → AVERTISSEMENT (auto, suggestion = valeur nettoyée).\n"
    "- Champ codé (Pays, Forme juridique, Type de voie, APE…) : si la valeur n'est pas un "
    "code valide mais correspond clairement à un libellé (ex. « FRANCE »→FR, « 62.01Z »→6201Z), "
    "c'est une ERREUR de type 'code' ; propose le bon code dans 'suggestion' ET 'candidates'. "
    "Forme juridique : auto-corrigeable (suggestion = meilleur code). Pays / Type de voie / APE : "
    "choix de l'utilisateur (auto_fixable=false, mais fournis candidates).\n"
    "- Champ obligatoire vide → ERREUR 'required' (auto_fixable=false).\n"
    "- Code* (identifiant unique de société) manquant → ERREUR 'required' ; ne jamais inventer.\n"
    "- N° de voie en intervalle (ex. 14-16) → AVERTISSEMENT 'length' (suggestion = premier nombre).\n"
    "- Les lignes « TOTAL »/vides ne sont pas des données : ne les valide pas comme erreurs."
)


# ----------------------------------------------------------------- VALIDATION
def llm_validate(imp, headers: list[str], rows: list[list[str]]) -> dict:
    """Le LLM renvoie les anomalies. Retourne {issues, usage, seconds}."""
    sample = [dict(zip(headers, r)) for r in rows]
    system = (
        "Tu es le moteur de validation d'imports de Cegid Entreprise. On te donne "
        "le schéma d'un modèle d'import, les tables de codes valides, et les lignes "
        "d'un fichier client. Tu dois repérer TOUTES les anomalies, ligne par ligne, "
        "colonne par colonne, en appliquant strictement le schéma et les conventions. "
        "Tu réponds UNIQUEMENT en JSON, sans texte autour."
    )
    facts = _deterministic_facts(imp, headers, rows)
    user = f"""MODÈLE : {imp.type} — {imp.label}
COLONNES (index. nom · type · contraintes) :
{_schema_brief(imp)}

{_tables_brief(imp)}

{facts}

{_RULES_HINT}

LIGNES DU FICHIER (index 0-based, dans l'ordre) :
{json.dumps(sample, ensure_ascii=False)}

Renvoie ce JSON :
{{"issues": [
  {{"row": <index 0-based de la ligne>,
    "column": "<nom EXACT de la colonne>",
    "severity": "Erreur" | "Avertissement",
    "kind": "format|number|date|code|length|required|siret|other",
    "value": "<valeur actuelle de la cellule>",
    "description": "<explication courte en français>",
    "auto_fixable": true | false,
    "suggestion": "<valeur corrigée si auto_fixable, sinon \\"\\">",
    "candidates": [{{"code": "<code>", "label": "<libellé>"}}]
  }}
]}}
Ne mets dans "candidates" que pour les anomalies de type 'code' nécessitant un choix.
N'invente aucune valeur. Si tout est correct, renvoie {{"issues": []}}."""
    res = L.complete_json(system, user, max_tokens=6000, reasoning_effort="low")
    data = res["data"] or {}
    issues = data.get("issues", []) if isinstance(data, dict) else []
    # normalise + ne garde que les colonnes connues
    valid_cols = set(headers)
    clean = []
    for it in issues:
        col = it.get("column", "")
        if col not in valid_cols:
            continue
        clean.append({
            "row": int(it.get("row", 0)),
            "column": col,
            "severity": "Erreur" if str(it.get("severity", "")).lower().startswith("err") else "Avertissement",
            "kind": it.get("kind", "other"),
            "value": str(it.get("value", "")),
            "description": it.get("description", ""),
            "auto_fixable": bool(it.get("auto_fixable", False)),
            "suggestion": str(it.get("suggestion", "")),
            "candidates": [c for c in (it.get("candidates") or []) if c.get("code")],
        })
    return {"issues": clean, "usage": res["usage"], "seconds": res["seconds"]}


# ---------------------------------------------- adaptateurs vers formats UI ----
def issues_to_cell_errors(headers, issues) -> list[dict]:
    out = []
    for it in issues:
        try:
            col = headers.index(it["column"])
        except ValueError:
            continue
        out.append({"row": it["row"], "col": col,
                    "type": it["severity"], "kind": it["kind"],
                    "value": it["value"], "desc": it["description"]})
    return out


def _col_flags(imp, col_name):
    for c in imp.columns:
        if c["name"] == col_name:
            return bool(c.get("identifier")), bool(c.get("conditional_code"))
    return False, False


def plan_from_issues(imp, headers, issues) -> dict:
    """Sépare en corrections automatiques et choix manuels, au format de l'UI."""
    autos = [it for it in issues if it["auto_fixable"] and it["suggestion"] != ""]
    manual = [it for it in issues if not (it["auto_fixable"] and it["suggestion"] != "")]

    # résumé auto (par colonne + type)
    summary = {}
    for it in autos:
        key = (it["column"], it["kind"])
        summary.setdefault(key, 0)
        summary[key] += 1
    summary_list = [{"icon": "🔧", "title": f"{c} corrigé ({k})", "count": n}
                    for (c, k), n in summary.items()]

    # groupes manuels (par colonne + kind)
    groups_map = {}
    for it in manual:
        key = (it["column"], it["kind"])
        groups_map.setdefault(key, {"values": {}})
        g = groups_map[key]["values"]
        v = it["value"]
        g.setdefault(v, {"count": 0, "cells": [], "rows": set(), "candidates": it["candidates"]})
        try:
            ci = headers.index(it["column"])
        except ValueError:
            continue
        g[v]["count"] += 1
        g[v]["cells"].append([it["row"], ci])
        g[v]["rows"].add(it["row"])

    groups = []
    for (col_name, kind), body in groups_map.items():
        try:
            ci = headers.index(col_name)
        except ValueError:
            continue
        ident, cond = _col_flags(imp, col_name)
        values = []
        for v, vb in body["values"].items():
            values.append({"value": v, "count": vb["count"], "cells": vb["cells"],
                           "rows": sorted(vb["rows"]), "candidates": vb["candidates"]})
        values.sort(key=lambda x: -x["count"])
        groups.append({
            "id": f"{col_name}:{kind}", "role": col_name, "col_name": col_name,
            "kind": kind, "cols": [ci], "severity": "Erreur",
            "auto": False, "label": kind, "count": sum(v["count"] for v in values),
            "identifier": ident, "conditional": cond, "values": values,
        })
    groups.sort(key=lambda g: -g["count"])
    return {"autos": autos, "summary": summary_list, "manual_plan": {"groups": groups}}


def apply_autos(headers, rows, autos) -> list[list[str]]:
    """Applique mécaniquement les corrections auto (cellule = suggestion),
    puis retire les lignes purement vides / 'TOTAL'."""
    new = [list(r) for r in rows]
    for it in autos:
        try:
            ci = headers.index(it["column"])
        except ValueError:
            continue
        ri = it["row"]
        if 0 <= ri < len(new) and 0 <= ci < len(new[ri]):
            new[ri][ci] = it["suggestion"]
    return new


def apply_action(headers, rows, action: dict) -> list[list[str]]:
    """Action manuelle choisie dans l'UI (mécanique, sans règle métier)."""
    new = [list(r) for r in rows]
    strat = action.get("strategy")
    if strat == "delete_rows":
        drop = set(action.get("rows") or [])
        if not drop and action.get("cells"):
            drop = {c[0] for c in action["cells"]}
        return [r for i, r in enumerate(new) if i not in drop]
    val = action.get("new_value", "")
    cells = action.get("cells")
    if cells:
        for ri, ci in cells:
            if 0 <= ri < len(new) and 0 <= ci < len(new[ri]):
                new[ri][ci] = val if strat != "clear" else ""
        return new
    cols = action.get("cols") or []
    target = action.get("value")
    for ci in cols:
        for r in new:
            if ci < len(r) and (target is None or r[ci] == target):
                r[ci] = val if strat != "clear" else ""
    return new


# ------------------------------------------------------------------ COMPARE
def llm_compare(imp, headers, rows, stored: list[dict | None]) -> dict:
    """Le LLM classe chaque ligne vs la base : new / changed / identical + diffs."""
    pairs = []
    for i, r in enumerate(rows):
        pairs.append({"row": i, "file": dict(zip(headers, r)), "stored": stored[i]})
    system = (
        "Tu compares des sociétés d'un fichier avec les enregistrements déjà présents "
        "en base. Pour chaque ligne : 'new' si aucun enregistrement stocké ; 'identical' "
        "si tous les champs correspondent ; 'changed' sinon, en listant EXACTEMENT les "
        "champs qui diffèrent (ancien → nouveau). Réponds UNIQUEMENT en JSON."
    )
    user = f"""LIGNES (file = fichier, stored = base ou null) :
{json.dumps(pairs, ensure_ascii=False)}

Renvoie :
{{"entities": [
  {{"row": <index>, "state": "new|changed|identical",
    "diffs": [{{"field": "<colonne>", "old": "<base>", "new": "<fichier>"}}]}}
]}}
Pour 'new' et 'identical', diffs = []."""
    res = L.complete_json(system, user, max_tokens=5000, reasoning_effort="low")
    data = res["data"] or {}
    ents = data.get("entities", []) if isinstance(data, dict) else []
    norm = []
    for e in ents:
        st = e.get("state", "new")
        st = st if st in ("new", "changed", "identical") else "new"
        norm.append({"row": int(e.get("row", 0)), "state": st,
                     "diffs": e.get("diffs", []) if st == "changed" else []})
    return {"entities": norm, "usage": res["usage"], "seconds": res["seconds"]}
