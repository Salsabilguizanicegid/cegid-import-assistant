"""
core/assistant.py — couche conversationnelle qui AGIT sur le fichier
====================================================================

Le `/chat` historique ne faisait que *répondre*. Ce module ajoute un assistant
qui **comprend une demande en langage libre et l'EXÉCUTE** sur les vraies lignes,
en s'appuyant sur le moteur de règles (validation / corrections / base).

Principe (réponse aux remarques « Collecteur augmenté ») :
  1. le LLM CLASSE l'intention + extrait les paramètres (JSON) — il ne touche
     jamais aux données ;
  2. Python EXÉCUTE de façon déterministe (trouver la ligne, modifier la
     cellule, compter, corriger) — donc **aucune invention** ;
  3. on revalide et on renvoie un résultat clair (avant/après, rapport, options).

Sans clé LLM, un classifieur de secours (mots-clés FR) couvre les cas catalogués,
donc l'assistant reste utile en démo.

Intentions : diagnostic · edition · guidage · aide_remplissage ·
              correction_masse · interrogation · autre
"""
from __future__ import annotations

import re
import unicodedata

from . import llm
from .validation import validate
from . import corrections as C
from . import registry


# --------------------------------------------------------------------- utils
def _deac(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or ""))
    return "".join(c for c in s if not unicodedata.combining(c)).lower().strip()


def _col(headers: list[str], *names) -> int:
    for n in names:
        if n in headers:
            return headers.index(n)
    return -1


def _cell(row, i):
    return (row[i] if 0 <= i < len(row) else "") or ""


def _names_block(names: list[str], cap: int = 12) -> str:
    """Liste à puces dédoublonnée et plafonnée, pour les réponses d'interrogation."""
    seen, uniq = set(), []
    for n in names:
        n = (n or "").strip()
        if n and n.lower() not in seen:
            seen.add(n.lower()); uniq.append(n)
    if not uniq:
        return ""
    shown = uniq[:cap]
    more = "" if len(uniq) <= cap else f"\n  … (+{len(uniq)-cap} autres)"
    return "\n  • " + "\n  • ".join(shown) + more


_COUNTRY = {"france": "FR", "allemagne": "DE", "espagne": "ES", "italie": "IT",
            "belgique": "BE", "suisse": "CH", "royaume-uni": "GB", "angleterre": "GB",
            "etats-unis": "US", "pays-bas": "NL", "portugal": "PT", "luxembourg": "LU",
            "maroc": "MA", "tunisie": "TN", "canada": "CA", "chine": "CN"}

# Île-de-France (région parisienne) : préfixes de code postal
_IDF = ("75", "77", "78", "91", "92", "93", "94", "95")

# synonymes → nom de colonne (on résout ensuite contre les en-têtes réels)
_FIELD_SYN = {
    "raison sociale": "Raison sociale", "nom": "Raison sociale", "denomination": "Raison sociale",
    "siret": "SIRET*", "pays": "Pays*", "code": "Code*", "referentiel": "Référentiel*",
    "forme": "Forme juridique", "forme juridique": "Forme juridique",
    "ville": "Adresse-ville", "code postal": "Adresse-code postal", "cp": "Adresse-code postal",
    "rue": "Adresse-rue", "adresse": "__ADRESSE__", "ape": "APE", "naf": "APE", "devise": "Devise",
}

_VOIE = {"rue", "avenue", "av", "boulevard", "bd", "impasse", "allee", "allée",
         "place", "chemin", "route", "quai", "cours", "passage"}


# ------------------------------------------------------- recherche d'une société
def _find_rows(headers, rows, target: str) -> list[int]:
    """Indices des lignes qui correspondent à `target` (code, SIRET ou raison)."""
    if not target:
        return []
    t = _deac(target)
    tdigits = re.sub(r"\D", "", target)
    ic, isr, ir = _col(headers, "Code*"), _col(headers, "SIRET*"), _col(headers, "Raison sociale")
    exact, partial = [], []
    for idx, r in enumerate(rows):
        code = _deac(_cell(r, ic))
        siret = re.sub(r"\D", "", _cell(r, isr))
        raison = _deac(_cell(r, ir))
        if code and code == t:
            exact.append(idx); continue
        if tdigits and len(tdigits) >= 9 and siret and tdigits in siret:
            exact.append(idx); continue
        if raison and (t in raison or raison in t) and len(t) >= 3:
            partial.append(idx)
    return exact or partial


# ------------------------------------------------------------ parsing d'adresse
def _parse_address(text: str) -> dict:
    """« 12 rue de Rivoli, 75001 Paris » → {n, rue, cp, ville} (au mieux)."""
    out = {}
    parts = [p.strip() for p in text.split(",") if p.strip()]
    for p in parts:
        mcp = re.search(r"\b(\d{5})\b", p)
        if mcp and "cp" not in out:
            out["cp"] = mcp.group(1)
            ville = p.replace(mcp.group(1), "").strip(" ,")
            if ville:
                out["ville"] = ville
            continue
        mnum = re.match(r"\s*(\d+)\s+(.*)", p)
        if mnum and "rue" not in out:
            out["n"] = mnum.group(1)
            out["rue"] = mnum.group(2).strip()
        elif "rue" not in out and p:
            out["rue"] = p
    return out


# ============================================================ CLASSIFICATION ==
_INTENTS = ("diagnostic", "edition", "guidage", "aide_remplissage",
            "correction_masse", "interrogation", "autre")


def _classify_llm(imp, headers, rows, message) -> dict | None:
    if not llm.available():
        return None
    sample = [dict(zip(headers, r)) for r in rows[:5]]
    system = (
        "Tu classes la demande d'un utilisateur d'un assistant d'import Cegid et tu "
        "extrais des paramètres. Réponds UNIQUEMENT en JSON valide. N'invente AUCUNE valeur.\n"
        "Intentions :\n"
        "- diagnostic : comprendre l'état (pourquoi rejeté, que manque-t-il, prêt à importer).\n"
        "- edition : l'utilisateur ORDONNE de modifier une donnée d'une société (mets, modifie, "
        "change, remplace, vide, par, =). Extrais target (code société), field et value.\n"
        "- guidage : l'utilisateur POSE une question de conseil/choix (quel référentiel ? comment "
        "gérer le SIRET d'une étrangère ?). Ce n'est PAS une édition.\n"
        "- aide_remplissage : comment remplir, colonnes obligatoires, exemple de ligne.\n"
        "- correction_masse : corriger automatiquement les anomalies, avec rapport.\n"
        "- interrogation : question sur le contenu (nombre FR/étrangères, région parisienne, "
        "référentiel TVA, anomalies corrigées, comptage).\n"
        "- autre : hors de ces cas.\n"
        "Champs (field) possibles : SIRET, Pays, Code, Raison sociale, Référentiel, Forme, "
        "Adresse, Ville, Code postal, APE. Pour « vider/laisser vide », mets value = \"__CLEAR__\".\n"
        "Exemples :\n"
        '  « Modifie le SIRET de SOC019 par 40483304800088 » → {"intent":"edition","target":"SOC019","field":"SIRET","value":"40483304800088","query":"autre","country":""}\n'
        '  « Pour SOC011 laisse le SIRET vide » → {"intent":"edition","target":"SOC011","field":"SIRET","value":"__CLEAR__","query":"autre","country":""}\n'
        '  « Mets la ville de SOC017 à Nice » → {"intent":"edition","target":"SOC017","field":"Ville","value":"Nice","query":"autre","country":""}\n'
        '  « La société SOC011 est en Allemagne, comment gérer le SIRET ? » → {"intent":"guidage","target":"SOC011","field":"","value":"","query":"autre","country":"DE"}\n'
        '  « Combien de sociétés étrangères ? » → {"intent":"interrogation","target":"","field":"","value":"","query":"pays_etrangeres","country":""}\n'
        'Format EXACT : {"intent":"...","target":"...","field":"...","value":"...",'
        '"query":"pays_fr|pays_etrangeres|region_parisienne|referentiel_tva|anomalies_corrigees|comptage|autre","country":"..."}'
    )
    user = (f"Colonnes : {', '.join(headers)}\n"
            f"Échantillon : {sample}\n"
            f"Demande : « {message} »\nJSON :")
    try:
        data = llm.complete_json(system, user, max_tokens=400)
        if isinstance(data, dict) and data.get("intent") in _INTENTS:
            return data
    except Exception:
        return None
    return None


CLEAR = "__CLEAR__"   # sentinelle « vider ce champ »


def _extract_edit(message: str) -> tuple[str, str, str]:
    """Extrait (target, field, value) d'une phrase d'édition, sans LLM.
    Gère « par / = / : / à / en », l'ordre « modifie X par Y », et « vider / laisser vide »."""
    m = message.strip()
    md = _deac(m)
    field = ""
    for key in ("code postal", "raison sociale", "forme juridique", "referentiel",
                "adresse", "siret", "pays", "ville", "forme", "code", "nom", "ape", "devise"):
        if key in md:
            field = key
            break
    # société visée : après « société … » ou un code/SIRET explicite (SOC001…)
    target = ""
    mt = re.search(r"soci[eé]t[eé]\s+([A-Za-z]{1,}[0-9]{1,}|[A-Za-z0-9\-]{3,})", m, re.I)
    if mt:
        target = mt.group(1)
    if not target:
        mt = re.search(r"\b([A-Za-z]{2,}[-_]?\d{2,})\b", m)   # code type SOC011
        if mt:
            target = mt.group(1)
    # intention « vider »
    clear = bool(re.search(r"\b(vide[rz]?|efface[rz]?|supprime[rz]?|enl[eè]ve[rz]?|retire[rz]?|"
                           r"laisse[rz]?\s+\w*\s*vide|sans\s+siret|aucun)\b", md))
    # valeur
    value = ""
    if field == "adresse":
        ma = re.search(r"adresse\s+(?:de\s+\S+\s+)?(.+)$", m, re.I)
        if ma:
            value = ma.group(1).strip(" .")
            value = re.sub(r"^(?:à|a|au|par|est|:|=|->|→)\s+", "", value, flags=re.I)
    if not value:
        mv = re.search(r"(?:est|vaut|devient|=|:|->|→|\bpar\b|\bà\b|\ben\b)\s+(.+)$", m, re.I)
        if mv:
            value = mv.group(1).strip(" .")
    if not value and clear:
        value = CLEAR
    # dernier recours : une suite de chiffres façon SIRET (avec ou sans espaces)
    if not value:
        mnum = re.search(r"\b(\d[\d\s ]{10,18}\d)\b", m)
        if mnum and (not target or re.sub(r"\D", "", mnum.group(1)) != re.sub(r"\D", "", target)):
            value = mnum.group(1).strip()
    return target, field, value


def _classify_fallback(headers, rows, message) -> dict:
    q = _deac(message)
    out = {"intent": "autre", "target": "", "field": "", "value": "", "query": "autre", "country": ""}

    def has(*w):
        return any(x in q for x in w)

    # pays mentionné
    for name, code in _COUNTRY.items():
        if name in q:
            out["country"] = code
            break

    # edition : « mets … / le siret de X est … / change … »
    mset = re.search(r"(?:siret|adresse|pays|ville|code postal|raison sociale|nom|forme)\s+"
                     r"(?:de|du|de la|pour)\s+(?:la\s+)?(?:societe\s+)?([a-z0-9\- ]+?)\s+(?:est|=|:)\s*(.+)", q)
    clear_verb = re.search(r"\b(vide[rz]?|efface[rz]?|supprime[rz]?|enl[eè]ve[rz]?|retire[rz]?|laisse[rz]?)\b", q)
    field_word = re.search(r"\b(siret|adresse|pays|ville|code postal|raison sociale|forme|referentiel|ape|code)\b", q)
    if has("mets", "met ", "ajoute", "change", "modifie", "remplace", "mettre") or mset or \
            (clear_verb and field_word) or \
            re.search(r"\b(siret|adresse|pays|ville)\b.*\b(est|:|par|=)\b", q):
        out["intent"] = "edition"
        out["target"], out["field"], out["value"] = _extract_edit(message)
        return out

    # correction de masse
    if has("corrige tout", "corrige toutes", "corrige ce que", "tout seul", "en masse",
           "automatiquement", "repare tout", "corrige le fichier", "corrige les anomalies",
           "corrige le format", "remets au format", "remettre au format"):
        out["intent"] = "correction_masse"
        return out

    # interrogation
    count_word = has("combien", "nombre de", "nombre d", "compte", "comptes", "quantite")
    if count_word and has("francaise", "france", "etrangere", "etranger"):
        out["intent"] = "interrogation"
        out["query"] = "pays_etrangeres" if has("etranger", "etrangere") else "pays_fr"
        if has("francaise", "france") and has("etranger", "etrangere"):
            out["query"] = "pays_fr_et_etrangeres"
        return out
    if has("region parisienne", "parisienne", "ile-de-france", "ile de france", "paris region"):
        out["intent"] = "interrogation"; out["query"] = "region_parisienne"; return out
    if has("referentiel", "regime") and has("tva"):
        out["intent"] = "interrogation"; out["query"] = "referentiel_tva"; return out
    if has("anomalies", "corrections", "erreurs") and has("corrige", "corrigees", "corrige", "corrigé"):
        out["intent"] = "interrogation"; out["query"] = "anomalies_corrigees"; return out
    if count_word and has("ligne", "societe", "entreprise", "enregistrement"):
        out["intent"] = "interrogation"; out["query"] = "comptage"; return out

    # aide remplissage
    if has("remplir", "colonnes obligatoires", "quelles colonnes", "champs obligatoires",
           "exemple de ligne", "exemple complet", "obligatoire", "indispensable"):
        out["intent"] = "aide_remplissage"; return out

    # guidage
    if has("quel referentiel", "quelle forme", "comment je gere", "comment gerer",
           "que choisir", "quel code", "conseille", "recommande", "cohérent", "coherent"):
        out["intent"] = "guidage"; return out

    # diagnostic
    if has("pourquoi", "rejete", "rejet", "bloque", "pret a importer", "prete a importer",
           "que manque", "qu'est-ce qui manque", "manque", "etat", "ou on en est", "importable",
           "erreur", "probleme", "souci"):
        out["intent"] = "diagnostic"; return out

    return out


def _classify(imp, headers, rows, message) -> dict:
    # Les requêtes catalguées DOIVENT être calculées en Python (réponse chiffrée
    # fiable), jamais « interprétées » par le LLM : on les détecte en priorité.
    fb = _classify_fallback(headers, rows, message)
    if fb["intent"] == "interrogation" and fb["query"] != "autre":
        return fb
    if fb["intent"] == "correction_masse":
        return fb
    # sinon, le LLM gère (meilleur pour l'édition, le guidage, le phrasé)…
    return _classify_llm(imp, headers, rows, message) or fb


# ================================================================ EXÉCUTEURS ==
def _diagnose(imp, headers, rows, params) -> dict:
    if not rows:
        return {"reply": "Aucun fichier n'est chargé pour l'instant — déposez d'abord "
                         "un fichier et je vous dirai s'il est prêt à importer."}
    target = params.get("target")
    errs = validate(imp, headers, rows)

    # cas « qu'est-ce qui manque sur la société X »
    if target:
        idxs = _find_rows(headers, rows, target)
        if not idxs:
            return {"reply": f"Je n'ai pas trouvé de société « {target} » dans le fichier."}
        i = idxs[0]
        line = i + 3  # n° de ligne tel que renvoyé par la validation (marqueur + en-tête)
        mine = [e for e in errs if e.get("Numéro de la ligne") == line]
        ir = _col(headers, "Raison sociale")
        nom = _cell(rows[i], ir) or target
        if not mine:
            return {"reply": f"✅ La société « {nom} » est complète : rien ne bloque son import."}
        block = [e for e in mine if e["Type"] == "Erreur"]
        warn = [e for e in mine if e["Type"] == "Avertissement"]
        parts = [f"Pour la société « {nom} », voici ce qui manque ou pose problème :"]
        for e in block:
            parts.append(f"  🔴 {e['Nom de la colonne']} — {e['Description']} (bloquant)")
        for e in warn:
            parts.append(f"  🟠 {e['Nom de la colonne']} — {e['Description']} (recommandé)")
        return {"reply": "\n".join(parts)}

    # diagnostic global
    block = [e for e in errs if e["Type"] == "Erreur"]
    warn = [e for e in errs if e["Type"] == "Avertissement"]
    if not block and not warn:
        return {"reply": "✅ Votre fichier est prêt à importer : aucune anomalie détectée."}
    by_col = {}
    for e in block:
        by_col[e["Nom de la colonne"]] = by_col.get(e["Nom de la colonne"], 0) + 1
    where = ", ".join(f"{c} ({n})" for c, n in sorted(by_col.items(), key=lambda kv: -kv[1])[:6])
    parts = []
    if block:
        parts.append(f"❌ Le fichier n'est pas encore importable : {len(block)} anomalie(s) "
                     f"bloquante(s)" + (f" sur {where}" if where else "") + ".")
    else:
        parts.append("Le fichier est importable, mais j'ai des recommandations.")
    if warn:
        parts.append(f"🟠 {len(warn)} point(s) recommandé(s) (corrigés automatiquement si vous lancez la correction).")
    # exemples concrets, en langage métier
    for e in block[:3]:
        parts.append(f"  • Ligne {e['Numéro de la ligne']}, « {e['Nom de la colonne']} » : {e['Description']}")
    parts.append("Dites « corrige tout ce que tu peux » et je m'en occupe, ou demandez le détail d'une société.")
    return {"reply": "\n".join(parts)}


def _edit(imp, headers, rows, params, memory) -> dict:
    target = params.get("target", "")
    field = params.get("field", "")
    value = (params.get("value", "") or "").strip()
    if not target:
        return {"reply": "Pour modifier une société, précisez laquelle (code, SIRET ou nom). "
                         "Ex. : « Pour la société SOC001, mets la ville à Lyon »."}
    idxs = _find_rows(headers, rows, target)
    if not idxs:
        return {"reply": f"Je n'ai pas trouvé de société « {target} » dans le fichier."}
    if len(idxs) > 1:
        ir = _col(headers, "Raison sociale"); ic = _col(headers, "Code*")
        lst = ", ".join(f"{_cell(rows[i], ic)}/{_cell(rows[i], ir)}" for i in idxs[:6])
        return {"reply": f"Plusieurs sociétés correspondent à « {target} » : {lst}. "
                         "Précisez le code exact."}
    i = idxs[0]
    new_rows = [list(r) for r in rows]
    changed = []

    fkey = _deac(field)
    col_name = _FIELD_SYN.get(fkey)
    if col_name is None and fkey:
        for h in headers:                      # correspondance directe avec un en-tête
            if _deac(h).strip("* ") == fkey:
                col_name = h
                break

    clearing = (value == CLEAR)

    # --- filet de sécurité : inférer le champ à partir de la FORME de la valeur
    #     (14 chiffres → SIRET, un pays → Pays, un code postal → adresse…)
    if not col_name and not clearing and value:
        digits = re.sub(r"\D", "", value)
        pays_tbl = registry.tables.get("pays_iso", {})
        if len(digits) == 14 and _col(headers, "SIRET*") >= 0:
            col_name = "SIRET*"
        elif (_deac(value) in _COUNTRY or
              (len(value) == 2 and value.isalpha() and value.upper() in pays_tbl)) and _col(headers, "Pays*") >= 0:
            col_name = "Pays*"
        elif re.search(r"\b\d{5}\b", value) or re.search(r"\d+\s+\w+", value):
            col_name = "__ADRESSE__"

    def _set(cname, val):
        ci = _col(headers, cname)
        if ci < 0:
            return
        old = _cell(new_rows[i], ci)
        new_rows[i][ci] = val
        changed.append({"row": i, "col": ci, "col_name": cname, "old": old, "new": val})

    # --- vider un champ -------------------------------------------------------
    if clearing:
        tgt = col_name if (col_name and col_name != "__ADRESSE__") else None
        if not tgt:
            return {"reply": f"Quel champ dois-je vider pour « {target} » ? "
                             f"Ex. : « vide le SIRET de {target} »."}
        _set(tgt, "")
    elif col_name == "__ADRESSE__":
        ad = _parse_address(value)
        if "n" in ad: _set("Adresse-n", ad["n"])
        if "rue" in ad: _set("Adresse-rue", ad["rue"])
        if "cp" in ad: _set("Adresse-code postal", ad["cp"])
        if "ville" in ad: _set("Adresse-ville", ad["ville"])
    elif col_name == "SIRET*":
        _set("SIRET*", re.sub(r"\D", "", value))         # normalise les chiffres
    elif col_name == "Pays*":
        code = _COUNTRY.get(_deac(value), value.upper())
        bc = C.best_code(code, "pays_iso", registry.tables)
        _set("Pays*", bc[0] if bc else code)
    elif col_name:
        _set(col_name, value)
    elif not value:
        return {"reply": f"Que dois-je modifier pour « {target} » ? Par exemple : "
                         f"« le SIRET de {target} est 404 833 048 00022 », "
                         f"« mets la ville de {target} à Lyon », ou « vide le SIRET de {target} »."}
    else:
        return {"reply": f"Je n'ai pas compris quel champ modifier pour « {target} » avec "
                         f"« {value} ». Précisez : adresse, SIRET, pays, ville, nom, code…"}

    if not changed:
        return {"reply": "Je n'ai pas pu appliquer la modification (champ introuvable dans ce modèle)."}

    ba = "; ".join(f"« {c['col_name']} » : {c['old'] or '(vide)'} → {c['new'] or '(vidé)'}"
                   for c in changed)
    return {"reply": f"✅ Fait sur « {target} » — {ba}.", "rows": new_rows, "changed": True,
            "before_after": changed}


def _query(imp, headers, rows, params, memory) -> dict:
    if not rows:
        return {"reply": "Déposez d'abord un fichier pour que je puisse l'interroger."}
    q = params.get("query", "autre")
    ip = _col(headers, "Pays*")
    ir = _col(headers, "Raison sociale")

    def _is_fr(v):
        return _deac(v) in ("fr", "france")

    if q in ("pays_fr", "pays_etrangeres", "pays_fr_et_etrangeres", "comptage_pays"):
        if ip < 0:
            return {"reply": "Ce modèle n'a pas de colonne Pays."}
        fr = [r for r in rows if _is_fr(_cell(r, ip))]
        etr = [r for r in rows if _cell(r, ip).strip() and not _is_fr(_cell(r, ip))]
        if q == "pays_fr":
            return {"reply": f"🇫🇷 {len(fr)} société(s) française(s) sur {len(rows)}."}
        if q == "pays_etrangeres":
            ex = ", ".join(_cell(r, ir) for r in etr[:6] if _cell(r, ir))
            return {"reply": f"🌍 {len(etr)} société(s) étrangère(s)"
                             + (f" — ex. : {ex}" if ex else "") + "."}
        return {"reply": f"🇫🇷 {len(fr)} française(s) et 🌍 {len(etr)} étrangère(s) "
                         f"(sur {len(rows)} lignes)."}

    if q == "region_parisienne":
        icp = _col(headers, "Adresse-code postal")
        if icp < 0:
            return {"reply": "Ce modèle n'a pas de colonne code postal pour filtrer la région."}
        match = [r for r in rows if _cell(r, icp).strip().startswith(_IDF)]
        return {"reply": f"🗼 {len(match)} société(s) en région parisienne (Île-de-France)"
                         + _names_block([_cell(r, ir) for r in match])}

    if q == "referentiel_tva":
        iref = _col(headers, "Référentiel*", "Référentiel")
        if iref < 0:
            return {"reply": "Ce modèle n'a pas de colonne Référentiel."}
        match = [r for r in rows if "tva" in _deac(_cell(r, iref))]
        return {"reply": f"🧾 {len(match)} société(s) avec un référentiel de TVA"
                         + _names_block([_cell(r, ir) for r in match])}

    if q == "anomalies_corrigees":
        rep = (memory or {}).get("last_report")
        if not rep or not rep.get("corrige"):
            return {"reply": "Je n'ai pas encore corrigé d'anomalies. Dites « corrige tout ce que tu peux »."}
        lines = "\n  • " + "\n  • ".join(a["title"] for a in rep["corrige"])
        return {"reply": f"J'ai corrigé {len(rep['corrige'])} type(s) d'anomalie :{lines}"}

    if q == "comptage":
        return {"reply": f"Le fichier contient {len(rows)} ligne(s) de données."}

    # inconnu → on laisse le Q&A généraliste répondre
    return {"_delegate": True}


def _guide(imp, headers, rows, params) -> dict:
    country = params.get("country", "")
    # société concernée (pour rendre les boutons actionnables)
    target = params.get("target", "")
    if not target:
        tgt, _f, _v = _extract_edit(params.get("_message", ""))
        target = tgt
    who = f"la société {target}" if target else "cette société"

    # société étrangère + SIRET
    if country and country != "FR":
        opts = [{"label": "Laisser le SIRET vide"}, {"label": "Mettre un identifiant local"}]
        if target:
            # le 1er bouton EXÉCUTE (vide le SIRET) ; le 2e invite à donner la valeur
            opts[0]["command"] = f"Pour la société {target}, vide le SIRET"
            opts[1]["hint"] = (f"Donnez-moi l'identifiant, ex. : « le SIRET de {target} "
                               f"est DE123456789 ».")
        return {"reply": f"Une société étrangère n'a pas de SIRET français — et dans cette "
                         f"version, le SIRET n'est **plus exigé** pour une société hors France. "
                         f"Pour {who}, deux choix :\n"
                         f"  1️⃣ Laisser le SIRET vide (recommandé).\n"
                         f"  2️⃣ Renseigner un identifiant local si votre paramétrage l'exige.",
                "options": opts}
    # référentiel
    opts = [{"label": "IS uniquement → IS-DC"}, {"label": "IS + TVA → IS-DC, TVA-AU"}]
    if target:
        opts[0]["command"] = f"Mets le référentiel de {target} à IS-DC"
        opts[1]["command"] = f"Mets le référentiel de {target} à IS-DC,TVA-AU"
    return {"reply": f"Le Référentiel décrit le régime fiscal (IS-DC pour l'impôt sur les "
                     f"sociétés, TVA-AU pour la TVA, CVAE…). Pour {who} : est-elle à l'IS, "
                     f"et assujettie à la TVA ?",
            "options": opts}


def _howto(imp, headers, rows, params) -> dict:
    req = [c["name"] for c in imp.columns if c.get("required")]
    coded = [c["name"] for c in imp.columns if c.get("is_code") or c.get("conditional_code")]
    parts = [f"Pour que l'import « {imp.label} » fonctionne :",
             f"  • Colonnes obligatoires : {', '.join(req)}.",
             f"  • Colonnes à code : {', '.join(coded)} (valeurs normalisées, ex. Pays = FR, pas « France »)."]
    # règle FR / étranger
    if "Pays*" in [c["name"] for c in imp.columns]:
        parts.append("  • Société française : SIRET obligatoire (14 chiffres, clé de Luhn). "
                     "Société étrangère : SIRET non exigé.")
    # exemple de ligne à partir d'une société réelle
    target = params.get("target")
    example = None
    if rows:
        idxs = _find_rows(headers, rows, target) if target else [0]
        if idxs:
            r = rows[idxs[0]]
            keep = [h for h in ("Code*", "Raison sociale", "SIRET*", "Pays*", "Référentiel*") if h in headers]
            example = ", ".join(f"{h}={_cell(r, _col(headers, h))}" for h in keep)
    if example:
        parts.append(f"  • Exemple de ligne de votre fichier : {example}.")
    else:
        parts.append("  • Exemple : Code=SOC001, Raison sociale=DEMO SARL, SIRET=52912345600012, "
                     "Pays=FR, Référentiel=IS-DC.")
    return {"reply": "\n".join(parts)}


def _massfix(imp, headers, rows, memory) -> dict:
    if not rows:
        return {"reply": "Déposez d'abord un fichier à corriger."}
    refused = {(f.get("col"), _deac(f.get("value")))
               for f in (memory or {}).get("refused", [])}
    new_rows, actions, _needs = C.assistant_autofix(imp, headers, rows)
    errs = validate(imp, headers, new_rows)
    plan = C.build_plan(imp, errs, only="manual")

    a_valider, impossible = [], []
    for g in plan["groups"]:
        for v in g["values"]:
            if (g["col_name"], _deac(v["value"])) in refused:
                continue
            cands = v.get("candidates") or []
            entry = {"col": g["col_name"], "kind": g["kind"], "value": v["value"],
                     "count": v["count"], "candidates": cands[:3], "cols": g.get("cols"),
                     "rows": v.get("rows")}
            if cands:
                a_valider.append(entry)
            else:
                impossible.append({"col": g["col_name"], "value": v["value"],
                                   "count": v["count"], "kind": g["kind"],
                                   "raison": _why_impossible(g["kind"])})

    report = {"corrige": actions, "a_valider": a_valider, "impossible": impossible}
    mem = dict(memory or {}); mem["last_report"] = report
    # plan complet (shape attendue par l'UI pour le flux de choix manuel)
    manual_plan = plan

    # phrase de synthèse
    nc, na, ni = len(actions), len(a_valider), len(impossible)
    parts = []
    if nc:
        parts.append(f"✅ J'ai corrigé automatiquement {nc} type(s) d'anomalie.")
    else:
        parts.append("Je n'ai trouvé aucune correction automatique sûre.")
    if na:
        parts.append(f"🟠 {na} cas demandent votre validation (je vous propose un code).")
    if ni:
        parts.append(f"🔴 {ni} cas que je ne peux pas traiter seul (ex. SIRET invalide, code manquant).")
    if not na and not ni:
        parts.append("Tout est corrigé : le fichier est prêt à importer.")
    return {"reply": " ".join(parts), "rows": new_rows, "changed": True,
            "report": report, "memory": mem, "manual_plan": manual_plan}


def _why_impossible(kind: str) -> str:
    return {"siret": "SIRET invalide (longueur ou clé de Luhn) — à corriger manuellement.",
            "required": "champ obligatoire vide — à saisir (non inventé).",
            "code": "valeur sans correspondance fiable — à choisir.",
            }.get(kind, "nécessite une décision manuelle.")


# ==================================================================== ENTRÉE ==
def handle(imp, headers, rows, message, memory=None, context=None) -> dict:
    """Point d'entrée unique. Renvoie une enveloppe uniforme (voir module docstring)."""
    memory = memory or {}
    params = _classify(imp, headers, rows, message)
    params["_message"] = message        # message brut, utile à certains exécuteurs
    intent = params.get("intent", "autre")

    if intent == "diagnostic":
        res = _diagnose(imp, headers, rows, params)
    elif intent == "edition":
        res = _edit(imp, headers, rows, params, memory)
    elif intent == "guidage":
        res = _guide(imp, headers, rows, params)
    elif intent == "aide_remplissage":
        res = _howto(imp, headers, rows, params)
    elif intent == "correction_masse":
        res = _massfix(imp, headers, rows, memory)
    elif intent == "interrogation":
        res = _query(imp, headers, rows, params, memory)
    else:
        res = {"_delegate": True}

    # délégation au Q&A généraliste (llm.answer + fallback riche existant)
    if res.get("_delegate"):
        ctx = dict(context or {})
        ctx.setdefault("headers", headers)
        ctx.setdefault("rows", rows)
        ans = llm.answer(message, ctx)
        res = {"reply": ans["reply"], "source": ans.get("source")}

    # enveloppe + revalidation des lignes finales
    final_rows = res.get("rows", rows)
    errs = validate(imp, headers, final_rows) if final_rows else []
    e_count = sum(1 for e in errs if e["Type"] == "Erreur")
    w_count = sum(1 for e in errs if e["Type"] == "Avertissement")
    out = {
        "intent": intent,
        "reply": res.get("reply", ""),
        "rows": final_rows,
        "changed": bool(res.get("changed")),
        "before_after": res.get("before_after", []),
        "report": res.get("report"),
        "options": res.get("options", []),
        "cell_errors": _cell_errors(errs),
        "error_count": e_count,
        "warning_count": w_count,
        "valid": e_count == 0,
        "source": res.get("source", "llm" if llm.available() else "fallback"),
        "memory": res.get("memory", memory),
        "manual_plan": res.get("manual_plan"),
        "params": params,
    }
    return out


def _cell_errors(errs: list[dict]) -> list[dict]:
    return [{"row": e["Numéro de la ligne"] - 3, "col": e["Numéro de la colonne"] - 1,
             "type": e["Type"], "kind": e.get("kind", "other"),
             "value": e.get("value", ""), "desc": e["Description"]} for e in errs]