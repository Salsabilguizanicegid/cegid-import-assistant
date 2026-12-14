"""
core/llm.py — couche LLM optionnelle de l'assistant conversationnel
===================================================================

Objectif : laisser l'utilisateur poser des questions libres et obtenir une
réponse intelligente ET contextuelle (l'assistant connaît l'import en cours,
les erreurs détectées, l'état de la base…).

Conception :
  • Provider-agnostique. La configuration vient de variables d'environnement.
  • Si AUCUNE clé n'est configurée, un "mode de secours" intégré répond quand
    même, en s'appuyant sur le contexte réel et sur la connaissance du produit.
    → l'assistant fonctionne sans clé (démo), et devient plus fin dès qu'on
      fournit une clé, SANS changer le reste du code.

Variables d'environnement :
  LLM_PROVIDER  = anthropic | openai | azure | none   (sinon auto-détection)
  LLM_API_KEY   = <clé>            (ou ANTHROPIC_API_KEY / OPENAI_API_KEY)
  LLM_MODEL     = nom du modèle    (valeurs par défaut par provider)
  LLM_BASE_URL  = URL de base      (OpenAI-compatible / Azure / Ollama)
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request

# charge un .env à la racine du projet s'il existe (clé Azure, etc.)
try:
    from dotenv import load_dotenv
    from pathlib import Path
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except Exception:
    pass

_TIMEOUT = 90

# compteur de coût cumulé (pour le banc de comparaison / l'affichage)
METRICS = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
           "total_tokens": 0, "seconds": 0.0}


def reset_metrics():
    for k in METRICS:
        METRICS[k] = 0 if k != "seconds" else 0.0


# --------------------------------------------------------------- configuration
def _provider() -> str:
    p = os.environ.get("LLM_PROVIDER", "").strip().lower()
    if p:
        return p
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    if os.environ.get("AZURE_OPENAI_API_KEY"):
        return "azure"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    return "none"


def _api_key(provider: str) -> str:
    if provider == "anthropic":
        return os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("LLM_API_KEY", "")
    if provider == "azure":
        return (os.environ.get("AZURE_OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY")
                or os.environ.get("LLM_API_KEY", ""))
    if provider == "openai":
        return os.environ.get("OPENAI_API_KEY") or os.environ.get("LLM_API_KEY", "")
    return os.environ.get("LLM_API_KEY", "")


def _base_url(provider: str) -> str:
    if provider == "azure":
        return (os.environ.get("AZURE_OPENAI_BASE_URL") or os.environ.get("LLM_BASE_URL")
                or "https://api.openai.com/v1").rstrip("/")
    return (os.environ.get("LLM_BASE_URL") or "https://api.openai.com/v1").rstrip("/")


def _model(provider: str) -> str:
    if provider == "azure" and os.environ.get("AZURE_OPENAI_MODEL"):
        return os.environ["AZURE_OPENAI_MODEL"]
    if os.environ.get("LLM_MODEL"):
        return os.environ["LLM_MODEL"]
    return {"anthropic": "claude-3-5-sonnet-20241022",
            "openai": "gpt-4o-mini",
            "azure": "gpt-5-mini"}.get(provider, "")


def _is_reasoning(model: str) -> bool:
    """Modèles 'reasoning' (gpt-5…, o1/o3/o4) : max_completion_tokens, pas de température."""
    m = (model or "").lower()
    return m.startswith(("gpt-5", "o1", "o3", "o4"))


def available() -> bool:
    """True when a real LLM is configured (a key is present)."""
    p = _provider()
    return p in ("anthropic", "openai", "azure") and bool(_api_key(p))


def status() -> dict:
    p = _provider()
    return {"available": available(), "provider": p if available() else "fallback",
            "model": _model(p) if available() else None}


# ------------------------------------------------------------- HTTP (std lib)
def _post_json(url: str, headers: dict, body: dict) -> dict:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8"))


def _call_anthropic(system: str, question: str, model: str, key: str) -> str:
    out = _post_json(
        "https://api.anthropic.com/v1/messages",
        {"x-api-key": key, "anthropic-version": "2023-06-01",
         "content-type": "application/json"},
        {"model": model, "max_tokens": 700, "system": system,
         "messages": [{"role": "user", "content": question}]},
    )
    parts = [b.get("text", "") for b in out.get("content", []) if b.get("type") == "text"]
    return "\n".join(p for p in parts if p).strip()


def _call_openai(system: str, question: str, model: str, key: str, base: str,
                 *, max_tokens: int = 700, force_json: bool = False,
                 reasoning_effort: str | None = "minimal") -> str:
    """Appel OpenAI/Azure compatible, sûr pour les modèles reasoning (gpt-5-mini).

    - gpt-5… : max_completion_tokens + reasoning_effort, PAS de temperature
      (sinon la réponse revient vide → ce qui cassait la v1).
    - autres : max_tokens + temperature=0.
    - force_json : force une sortie JSON (response_format).
    """
    url = f"{base.rstrip('/')}/chat/completions"
    headers = {"api-key": key, "Authorization": f"Bearer {key}",
               "content-type": "application/json"}
    body: dict = {"model": model,
                  "messages": [{"role": "system", "content": system},
                               {"role": "user", "content": question}]}
    if _is_reasoning(model):
        body["max_completion_tokens"] = max_tokens
        if reasoning_effort:
            body["reasoning_effort"] = reasoning_effort
    else:
        body["max_tokens"] = max_tokens
        body["temperature"] = 0
    if force_json:
        body["response_format"] = {"type": "json_object"}

    t0 = time.time()
    try:
        out = _post_json(url, headers, body)
    except urllib.error.HTTPError as e:
        # certains déploiements refusent response_format/temperature/reasoning_effort
        if e.code == 400:
            for k in ("response_format", "temperature", "reasoning_effort"):
                body.pop(k, None)
            out = _post_json(url, headers, body)
        else:
            raise
    dt = time.time() - t0

    choice = (out.get("choices") or [{}])[0]
    text = (choice.get("message", {}).get("content", "") or "").strip()
    usage = out.get("usage", {}) or {}
    METRICS["calls"] += 1
    METRICS["prompt_tokens"] += usage.get("prompt_tokens", 0)
    METRICS["completion_tokens"] += usage.get("completion_tokens", 0)
    METRICS["total_tokens"] += usage.get("total_tokens", 0)
    METRICS["seconds"] += dt
    return text


# ----------------------------------------------- appels unifiés (texte / JSON)
def complete(system: str, user: str, *, max_tokens: int = 900,
             force_json: bool = False, reasoning_effort: str | None = "minimal") -> str:
    """Un seul point d'appel texte, quel que soit le provider. Lève en cas d'échec."""
    provider = _provider()
    if provider == "anthropic":
        return _call_anthropic(system, user, _model(provider), _api_key(provider))
    if provider in ("openai", "azure"):
        return _call_openai(system, user, _model(provider), _api_key(provider),
                            _base_url(provider), max_tokens=max_tokens,
                            force_json=force_json, reasoning_effort=reasoning_effort)
    raise RuntimeError("Aucun LLM configuré.")


def _parse_json(txt: str):
    t = (txt or "").strip()
    if t.startswith("```"):
        t = t.strip("`")
        if t[:4].lower() == "json":
            t = t[4:]
        t = t.strip()
    try:
        return json.loads(t)
    except Exception:
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        i, j = t.find(opener), t.rfind(closer)
        if 0 <= i < j:
            try:
                return json.loads(t[i:j + 1])
            except Exception:
                continue
    raise ValueError(f"Réponse LLM non-JSON : {txt[:200]}")


def complete_json(system: str, user: str, *, max_tokens: int = 1200,
                  reasoning_effort: str | None = "minimal") -> dict:
    """Appelle le LLM et parse la réponse en JSON (tolérant)."""
    txt = complete(system, user, max_tokens=max_tokens, force_json=True,
                   reasoning_effort=reasoning_effort)
    return _parse_json(txt)


def selftest() -> dict:
    """Vérif rapide de connexion — utile pour /llm/selftest."""
    try:
        r = complete("Tu réponds en JSON.", 'Réponds exactement {"ok": true}.',
                     max_tokens=20, force_json=True)
        return {"ok": True, "reply": r[:120], "model": _model(_provider())}
    except Exception as e:
        return {"ok": False, "error": str(e)[:300], "model": _model(_provider())}


# ------------------------------------------------------------- prompt / context
_BASE_SYSTEM = (
    "Tu es l'assistant d'import de Cegid Entreprise. Ton domaine : l'import de "
    "fichiers (Sociétés/Portefeuille, dons 2069RCI-IV, Balance, Écritures…), le "
    "contenu et la structure du fichier en cours (colonnes, types, valeurs, "
    "lignes), les règles métier (SIRET, APE/NAF, Pays, Référentiel, Code…), la "
    "signification et la correction des erreurs, et l'état de la base de données.\n"
    "COMPRENDS TOUTE formulation : questions directes, vagues, mal orthographiées, "
    "familières ou techniques ; reformule mentalement si besoin et réponds au "
    "fond. Appuie-toi sur le CONTEXTE (schéma, échantillon de lignes, erreurs, "
    "base) pour des réponses précises et chiffrées. Si l'information n'est pas "
    "dans le contexte (ex. une ligne non fournie), dis-le simplement.\n"
    "PÉRIMÈTRE : si la question est hors sujet (cuisine, sport, météo, actualité, "
    "culture générale, codage non lié, etc.), réponds poliment et brièvement que "
    "tu es spécialisé dans l'assistance à l'import Cegid et que tu ne peux pas "
    "aider sur ce sujet, puis propose de revenir au fichier/à l'import.\n"
    "STYLE : français, clair, concret, pédagogue ; va à l'essentiel. N'invente "
    "JAMAIS de valeurs, de SIRET, de codes ou de chiffres."
)


def _context_block(ctx: dict) -> str:
    """Rich, factual context the model can rely on to answer precisely."""
    if not ctx:
        return ""
    lines = []
    if ctx.get("type"):
        lines.append(f"Import en cours : {ctx['type']}"
                     + (f" — {ctx['label']}" if ctx.get("label") else ""))
    if ctx.get("col_count"):
        lines.append(f"Nombre de colonnes du modèle : {ctx['col_count']}")
    if ctx.get("columns"):
        cols = ctx["columns"]
        shown = ", ".join(
            c["name"] + ("*" if c.get("required") and not c["name"].endswith("*") else "")
            + (" [code]" if c.get("coded") else "")
            for c in cols[:40])
        more = "" if len(cols) <= 40 else f" … (+{len(cols)-40})"
        lines.append("Colonnes : " + shown + more)
    elif ctx.get("required"):
        lines.append("Colonnes obligatoires : " + ", ".join(ctx["required"]))
    if ctx.get("rules"):
        lines.append("Règles clés : " + " ; ".join(ctx["rules"]))
    if ctx.get("row_count") is not None:
        lines.append(f"Lignes dans le fichier : {ctx['row_count']}")
    if ctx.get("sample_rows"):
        sr = ctx["sample_rows"][:6]
        def _compact(d):
            keep = [k for k in ("Code*", "Raison sociale", "SIRET*", "Pays*",
                                "Référentiel*", "APE", "Adresse-ville") if k in d]
            if not keep:
                keep = list(d.keys())[:6]
            return ", ".join(f"{k}={d.get(k,'')}" for k in keep)
        lines.append("Échantillon de lignes :\n    " + "\n    ".join(_compact(r) for r in sr))
    if ctx.get("step"):
        lines.append(f"Étape actuelle : {ctx['step']}")
    if ctx.get("error_count") is not None:
        lines.append(f"Erreurs : {ctx.get('error_count', 0)} ; "
                     f"avertissements : {ctx.get('warning_count', 0)}")
    errs = ctx.get("errors") or ctx.get("error_examples")
    if errs:
        ex = "; ".join(f"[{e.get('col','?')}] {e.get('desc','')}" for e in errs[:8])
        lines.append("Erreurs détaillées : " + ex)
    if ctx.get("db") is not None:
        lines.append(f"Base de données : {ctx['db']} société(s) enregistrée(s)")
    if ctx.get("db_sample"):
        ds = "; ".join(f"{r.get('Code','')}/{r.get('Raison sociale','')}"
                       for r in ctx["db_sample"][:6])
        lines.append("Échantillon base : " + ds)
    if ctx.get("db_counts"):
        c = ctx["db_counts"]
        lines.append(f"Comparaison base : {c.get('new',0)} nouvelle(s), "
                     f"{c.get('changed',0)} modifiée(s), {c.get('identical',0)} identique(s)")
    return ("\n\nCONTEXTE ACTUEL :\n" + "\n".join(f"- {l}" for l in lines)) if lines else ""


# --------------------------------------------------------------------- answer
def answer(question: str, context: dict | None = None) -> dict:
    """Return {reply, source} where source is 'llm' or 'fallback'."""
    context = context or {}
    system = _BASE_SYSTEM + _context_block(context)
    provider = _provider()
    if available():
        key = _api_key(provider)
        model = _model(provider)
        try:
            if provider == "anthropic":
                reply = _call_anthropic(system, question, model, key)
            else:  # openai & azure (OpenAI-compatible)
                reply = _call_openai(system, question, model, key, _base_url(provider))
            if reply:
                return {"reply": reply, "source": "llm", "provider": provider}
        except Exception as e:                      # network/key/quota → graceful fallback
            fb = _fallback(question, context)
            return {"reply": fb, "source": "fallback",
                    "note": f"Modèle indisponible ({e.__class__.__name__}) — réponse de secours."}
    return {"reply": _fallback(question, context), "source": "fallback"}


# -------------------------------------------------- explain an applied auto-fix
def explain_fix(actions: list[dict], needs_user: list[dict], context: dict | None = None) -> dict:
    """Natural-language recap of what the assistant corrected and what remains.
    Uses the LLM if configured, else a clear templated summary."""
    context = context or {}
    done = "; ".join(a.get("title", "") for a in (actions or []))[:800]
    remain = "; ".join(f"{n.get('count',1)}× {n.get('col','?')} ({n.get('kind','')})"
                       for n in (needs_user or []))

    if available():
        system = (_BASE_SYSTEM + _context_block(context) +
                  "\n\nTu viens d'appliquer des corrections automatiques sûres. "
                  "Rédige un court récapitulatif (2-4 phrases), chaleureux et clair, "
                  "de ce qui a été corrigé, puis indique ce qui reste à décider par "
                  "l'utilisateur, sans inventer.")
        q = f"Corrections appliquées : {done or 'aucune'}.\nÀ décider : {remain or 'rien'}."
        try:
            provider = _provider()
            if provider == "anthropic":
                reply = _call_anthropic(system, q, _model(provider), _api_key(provider))
            else:
                reply = _call_openai(system, q, _model(provider), _api_key(provider),
                                     _base_url(provider))
            if reply:
                return {"reply": reply, "source": "llm"}
        except Exception:
            pass

    # templated fallback
    n = len(actions or [])
    if n:
        parts = [f"✅ J'ai appliqué {n} correction(s) automatique(s) en toute sécurité."]
    else:
        parts = ["Je n'ai trouvé aucune correction automatique sûre à appliquer."]
    if needs_user:
        tot = sum(x.get("count", 1) for x in needs_user)
        parts.append(f"Il reste {tot} cas qui demandent votre décision "
                     "(SIRET invalide, code manquant ou valeur ambiguë) — je vous les présente une par une.")
    else:
        parts.append("Tout est corrigé : on peut passer à la suite.")
    return {"reply": " ".join(parts), "source": "fallback"}


# ----------------------------------------------- built-in context-aware fallback
# Answers common questions from the product's own knowledge + live context, so
# the assistant is useful even with no API key configured.
def _deac(s: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", str(s))
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


_OFFTOPIC = ["recette", "cuisine", "cuisiner", "gateau", "foot", "football", "sport",
             "match", "meteo", "film", "serie", "musique", "chanson", "blague",
             "poeme", "president", "capitale", "weather", "recipe", "joke", "nba",
             "covid", "politique", "bitcoin", "crypto", "horoscope", "traduis",
             "translate", "actualite", "histoire de france", "qui a gagne"]
_INSCOPE = ["import", "fichier", "colonne", "champ", "ligne", "societe", "siret",
            "ape", "naf", "pays", "referentiel", "tva", "code", "erreur",
            "avertissement", "base", "donnee", "cegid", "2069", "balance",
            "ecriture", "portefeuille", "validation", "corriger", "modele",
            "raison sociale", "forme juridique", "ville", "devise", "luhn"]

_COUNTRY_ALIAS = {"france": "FR", "allemagne": "DE", "espagne": "ES", "italie": "IT",
                  "belgique": "BE", "suisse": "CH", "royaume-uni": "GB",
                  "etats-unis": "US", "pays-bas": "NL", "portugal": "PT"}

_COL_SYNONYMS = {"nom": "Raison sociale", "raison sociale": "Raison sociale",
                 "ville": "Adresse-ville",
                 "forme": "Forme juridique", "forme juridique": "Forme juridique",
                 "code postal": "Adresse-code postal", "cp": "Adresse-code postal",
                 "pays": "Pays*", "siret": "SIRET*", "code": "Code*",
                 "referentiel": "Référentiel*", "ape": "APE", "devise": "Devise"}


def _find_column(qd: str, headers: list) -> str | None:
    if not headers:
        return None
    # synonyms first (longest match wins)
    for syn in sorted(_COL_SYNONYMS, key=len, reverse=True):
        if syn in qd and _COL_SYNONYMS[syn] in headers:
            return _COL_SYNONYMS[syn]
    # then header names themselves
    best = None
    for h in headers:
        hd = _deac(h).strip("* ").strip()
        if hd and hd in qd:
            if best is None or len(hd) > len(_deac(best)):
                best = h
    return best


def _fallback(question: str, ctx: dict) -> str:
    q = (question or "").lower().strip()
    qd = _deac(q)
    headers = ctx.get("headers") or []
    rows = ctx.get("rows") or []

    def has(*words):
        return any(w in qd for w in words)

    def col_idx(name):
        return headers.index(name) if name in headers else -1

    # 0) hors-sujet (poli)
    if any(w in qd for w in _OFFTOPIC) and not any(w in qd for w in _INSCOPE):
        return ("Je suis spécialisé dans l'assistance à l'import Cegid (fichiers, "
                "colonnes, règles, erreurs, base de données). Je ne peux pas vous "
                "aider sur ce sujet 🙂 — mais posez-moi n'importe quelle question sur "
                "votre fichier ou votre import, et j'y répondrai avec plaisir.")

    # ============================ CONTENU DU FICHIER ==========================
    # nombre de lignes
    if has("combien") and has("ligne", "societe", "entreprise", "entite", "enregistrement") \
            and not has("base") and not any(nm in qd for nm in _COUNTRY_ALIAS) \
            and not has("pays", "ville", "forme", "referentiel", "ape"):
        n = ctx.get("row_count", len(rows))
        if n:
            return f"Le fichier contient actuellement {n} ligne(s) de données."
        return "Aucun fichier n'est chargé pour l'instant — déposez d'abord un fichier."

    # nombre de colonnes
    if has("combien") and has("colonne", "champ"):
        n = ctx.get("col_count") or len(headers)
        if n:
            return f"Le modèle « {ctx.get('type','')} » comporte {n} colonne(s)."

    # lister les colonnes / structure / features
    if (has("quelles colonnes", "quels champs", "liste des colonnes", "les colonnes",
            "noms des colonnes", "structure du fichier", "features", "caracteristiques",
            "quelles sont les colonnes", "colonnes du fichier", "champs du fichier")
            and not has("obligatoire", "requis", "indispensable")):
        names = headers or [c["name"] for c in (ctx.get("columns") or [])]
        if names:
            head = ", ".join(names[:40]) + (f" … (+{len(names)-40})" if len(names) > 40 else "")
            req = ctx.get("required")
            extra = f" Obligatoires : {', '.join(req)}." if req else ""
            return f"Les colonnes du modèle sont : {head}.{extra}"
        return "Choisissez d'abord un import pour voir ses colonnes."

    # colonnes obligatoires
    if has("obligatoire", "requis", "required", "indispensable"):
        req = ctx.get("required")
        if req:
            return "Les colonnes obligatoires sont : " + ", ".join(req) + "."

    # valeurs / répartition d'une colonne
    target = _find_column(qd, headers)
    if target and rows and has("valeur", "valeurs", "distinct", "differentes", "liste",
                               "repartition", "repartir", "combien", "quelles", "quels"):
        i = col_idx(target)
        vals = {}
        for r in rows:
            v = (r[i] if i < len(r) else "").strip()
            if v:
                vals[v] = vals.get(v, 0) + 1
        if vals:
            top = sorted(vals.items(), key=lambda kv: -kv[1])[:10]
            listing = ", ".join(f"{v} ({n})" for v, n in top)
            more = "" if len(vals) <= 10 else f" … ({len(vals)} valeurs distinctes)"
            return f"Répartition de « {target} » : {listing}{more}."

    # filtre par pays (ex. « combien en France », « sociétés en Allemagne »)
    ip = col_idx("Pays*")
    if ip >= 0 and rows:
        accept, label = None, None
        for name, code in _COUNTRY_ALIAS.items():
            if name in qd:
                accept = {code, name.upper()}            # DE or ALLEMAGNE
                label = code
                break
        if accept is None:
            present = {(r[ip] if ip < len(r) else "").upper() for r in rows}
            for tok in re.findall(r"\b[a-z]{2}\b", qd):   # un code pays explicite (fr, de…)
                if tok.upper() in present:
                    accept = {tok.upper()}; label = tok.upper()
                    break
        if accept:
            ir = col_idx("Raison sociale")
            match = [r for r in rows if (r[ip] if ip < len(r) else "").upper() in accept]
            names = [r[ir] for r in match[:6] if ir >= 0 and ir < len(r)]
            ex = (" — ex. : " + ", ".join(n for n in names if n)) if names else ""
            return f"{len(match)} société(s) ont le pays « {label} »{ex}."

    # recherche d'une société précise (par code ou SIRET présent dans la question)
    if rows and (has("societe", "ligne", "trouve", "cherche", "montre", "affiche", "info")
                 or re.search(r"\b\d{9,14}\b", qd)):
        ic, ir, isr = col_idx("Code*"), col_idx("Raison sociale"), col_idx("SIRET*")
        token = None
        m = re.search(r"\b([a-z]{2,}\d{2,}|\d{9,14})\b", qd)   # code-like or SIRET, needs digits
        if m:
            token = m.group(1)
        if token:
            td = _deac(token)
            for r in rows:
                fields = [(_deac(r[x]) if 0 <= x < len(r) else "") for x in (ic, isr, ir)]
                if any(td and td in f for f in fields):
                    parts = []
                    if ic >= 0: parts.append(f"Code={r[ic]}")
                    if ir >= 0: parts.append(f"Raison sociale={r[ir]}")
                    if isr >= 0: parts.append(f"SIRET={r[isr]}")
                    ipp = col_idx("Pays*")
                    if ipp >= 0: parts.append(f"Pays={r[ipp]}")
                    return "Société trouvée : " + ", ".join(parts) + "."
            return f"Je n'ai pas trouvé « {token} » dans le fichier chargé."

    # ================================ ERREURS =================================
    if has("erreur", "rouge", "orange", "avertissement", "corriger", "pourquoi",
           "probleme", "souci"):
        ec = ctx.get("error_count")
        errs = ctx.get("errors") or ctx.get("error_examples") or []
        if ec:
            # regrouper par colonne
            by = {}
            for e in errs:
                by.setdefault(e.get("col", "?"), 0)
                by[e.get("col", "?")] += 1
            where = ", ".join(f"{c} ({n})" for c, n in sorted(by.items(), key=lambda kv: -kv[1])[:6])
            ex = ""
            if errs:
                ex = " Exemple : " + "; ".join(
                    f"« {e.get('col','?')} » — {e.get('desc','')}" for e in errs[:2])
            return (f"Votre fichier a {ec} erreur(s) et {ctx.get('warning_count',0)} "
                    f"avertissement(s). Colonnes concernées : {where}.{ex} "
                    "Cliquez « Corriger » (ou « ✨ Corriger avec l'assistant ») pour lancer "
                    "les corrections.")
        if ctx.get("warning_count"):
            return (f"Il n'y a pas d'erreur bloquante, seulement {ctx['warning_count']} "
                    "avertissement(s) (orange), corrigés automatiquement.")
        return ("Les cellules rouges sont des erreurs bloquantes et les oranges des "
                "avertissements (corrigés automatiquement). Dites-moi la colonne qui vous "
                "intéresse et je l'explique.")

    # greetings / capabilities
    if has("bonjour", "salut", "hello", "coucou") and len(q) < 20:
        return ("Bonjour 👋 Je suis l'assistant d'import. Je peux vous guider pour "
                "importer un fichier, expliquer les erreurs et vous aider à les "
                "corriger. Dites-moi par exemple « je veux importer des sociétés ».")
    if has("que peux-tu", "que sais-tu", "tu peux faire quoi", "aide", "help", "capacités"):
        return ("Je peux : identifier le bon type d'import, vérifier votre fichier, "
                "expliquer chaque erreur (SIRET, APE, Pays…), proposer des corrections, "
                "comparer vos données avec la base (nouvelles/modifiées/identiques) et "
                "lancer l'import. Posez-moi une question, ou décrivez ce que vous voulez importer.")

    # list imports
    if has("quels imports", "types d'import", "liste des imports", "quels types", "imports disponibles"):
        return ("Les imports disponibles sont notamment : Sociétés (Portefeuille), "
                "2069RCI-IV (dons / mécénat), Balance mono-liasse, Balance multi-liasses "
                "et Écritures comptables. Dites-moi lequel vous intéresse.")

    # SIRET
    if has("siret", "luhn"):
        return ("Le SIRET identifie un établissement : 14 chiffres, avec une clé de "
                "contrôle (algorithme de Luhn). Dans l'import, un SIRET avec des espaces "
                "est normalisé automatiquement ; un SIRET non numérique (ex. « N/A ») ou "
                "une clé invalide est signalé comme erreur. C'est aussi la clé utilisée "
                "pour comparer avec la base (éviter les doublons).")

    # APE / NAF
    if has("ape", "naf"):
        return ("L'APE est le code d'activité (nomenclature NAF, ex. 6201Z). Il n'est "
                "exigé que si « TVA-AU » figure dans la colonne Référentiel de la ligne. "
                "Un code mal écrit (62.01Z, 6201z) est normalisé ; un code inexistant est "
                "signalé et l'assistant propose les codes NAF les plus proches.")

    # Pays
    if has("pays", "iso"):
        return ("Le Pays attendu est un code ISO (FR, DE, …). Si le fichier contient un "
                "libellé comme « FRANCE », l'assistant le signale et propose le bon code "
                "(ici FR) à valider.")

    # Référentiel / TVA-AU
    if has("référentiel", "referentiel", "tva-au", "tva au"):
        return ("La colonne Référentiel contient des codes séparés par des virgules "
                "(ex. IS-DC, CVAE). Le code « TVA-AU » a un effet particulier : sa "
                "présence rend le code APE obligatoire et contrôlé sur la même ligne.")

    # Code* (business key)
    if has("code", "clé", "cle", "identifiant") and has("société", "societe", "société*", "unique", "vide", "manquant"):
        return ("Le Code est la clé métier unique d'une société, définie par le client. "
                "S'il manque, on ne l'invente pas : vous le saisissez manuellement, ou "
                "vous supprimez la ligne. Il sert d'identifiant dans votre portefeuille.")

    # database behaviour / counts
    if has("base de donnée", "base de données", "doublon", "duplicat"):
        db = ctx.get("db")
        extra = f" Elle contient actuellement {db} société(s)." if db is not None else ""
        return ("Avant l'import final, vos lignes sont comparées à la base par SIRET : "
                "chaque société est « nouvelle », « modifiée » (on montre les champs qui "
                "changent) ou « identique » (déjà à jour, non ré-importée). Les mises à "
                "jour écrasent l'existant, sans doublon." + extra)
    if has("combien", "nombre") and has("base", "société", "societe", "enregistré", "enregistre"):
        db = ctx.get("db")
        if db is not None:
            return f"La base contient actuellement {db} société(s) enregistrée(s)."
        return "Importez d'abord un fichier : la base démarre vide et grandit à chaque import."

    # explain current errors (context-aware)
    if has("erreur", "rouge", "orange", "avertissement", "corriger", "pourquoi"):
        ec = ctx.get("error_count")
        if ec:
            ex = ctx.get("error_examples") or []
            detail = ""
            if ex:
                detail = " Par exemple : " + " ; ".join(
                    f"« {e.get('col','?')} » — {e.get('desc','')}" for e in ex[:3])
            return (f"Votre fichier a {ec} erreur(s) et {ctx.get('warning_count',0)} "
                    f"avertissement(s).{detail} Les cellules rouges sont des erreurs "
                    "bloquantes, les oranges des avertissements corrigés automatiquement. "
                    "Cliquez « Corriger » pour lancer les corrections automatiques, puis "
                    "choisissez les cas qui demandent une décision.")
        return ("Les cellules rouges sont des erreurs bloquantes et les oranges des "
                "avertissements (corrigés automatiquement). Je peux expliquer un cas précis "
                "si vous me dites lequel.")

    # how does the flow work
    if has("comment", "étapes", "etapes", "process", "fonctionne", "marche"):
        return ("Le parcours : 1) vous choisissez l'import, 2) vous déposez le fichier, "
                "3) on vérifie les colonnes et les données, 4) on corrige les erreurs "
                "(automatiquement + vos choix), 5) on compare avec la base, 6) vous "
                "sélectionnez ce qu'il faut importer et vous confirmez.")

    # default
    return ("Je ne suis pas sûr d'avoir saisi votre question — reformulez-la et je ferai "
            "de mon mieux. Je peux notamment répondre sur : le contenu de votre fichier "
            "(nombre de lignes, colonnes, valeurs, répartitions, une société précise), "
            "les règles (SIRET, APE, Pays, Référentiel, Code), la signification et la "
            "correction des erreurs, et l'état de la base de données.")
