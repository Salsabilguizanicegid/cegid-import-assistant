"""
core/llm_client.py — client LLM unique de la version "tout LLM" (v2)
====================================================================

Toute la logique métier de cette version (validation, correction, comparaison)
passe par UN SEUL point : `complete_json(...)`. Le client :
  • parle le format OpenAI v1 / Azure AI (chat/completions) ;
  • gère les modèles récents type gpt-5-mini (max_completion_tokens, pas de
    temperature personnalisée) ;
  • force une sortie JSON (response_format json_object) ;
  • mesure le temps et les tokens de CHAQUE appel (pour comparer au coût de la
    version "règles").

Configuration (.env à la racine, chargé automatiquement) :
  AZURE_OPENAI_API_KEY   = <clé>
  AZURE_OPENAI_BASE_URL  = https://<ressource>.services.ai.azure.com/openai/v1/
  AZURE_OPENAI_MODEL     = gpt-5-mini
Compat OpenAI standard : OPENAI_API_KEY / OPENAI_BASE_URL / OPENAI_MODEL.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

# charge le .env s'il existe (python-dotenv est déjà installé)
try:
    from dotenv import load_dotenv
    from pathlib import Path
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except Exception:
    pass

_TIMEOUT = 90


class LLMError(RuntimeError):
    pass


# ----------------------------------------------------------------- config
def _cfg() -> dict:
    key = os.environ.get("AZURE_OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY") or os.environ.get("LLM_API_KEY", "")
    base = (os.environ.get("AZURE_OPENAI_BASE_URL") or os.environ.get("OPENAI_BASE_URL")
            or os.environ.get("LLM_BASE_URL") or "https://api.openai.com/v1")
    model = (os.environ.get("AZURE_OPENAI_MODEL") or os.environ.get("OPENAI_MODEL")
             or os.environ.get("LLM_MODEL") or "gpt-5-mini")
    return {"key": key, "base": base.rstrip("/"), "model": model}


def available() -> bool:
    return bool(_cfg()["key"])


def status() -> dict:
    c = _cfg()
    return {"available": bool(c["key"]), "model": c["model"],
            "base_url": c["base"], "engine": "llm"}


# a running tally of everything the LLM cost this process (for the benchmark)
METRICS = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
           "total_tokens": 0, "seconds": 0.0}


def reset_metrics():
    for k in METRICS:
        METRICS[k] = 0 if k != "seconds" else 0.0


def _is_reasoning(model: str) -> bool:
    m = model.lower()
    return m.startswith(("gpt-5", "o1", "o3", "o4"))


# --------------------------------------------------------------- the call
def _post(url: str, headers: dict, body: dict) -> dict:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8"))


def complete(system: str, user: str, *, max_tokens: int = 1500,
             force_json: bool = True, reasoning_effort: str | None = "minimal") -> dict:
    """Low-level call. Returns {text, usage, seconds}. Raises LLMError on failure."""
    c = _cfg()
    if not c["key"]:
        raise LLMError("Aucune clé LLM configurée (AZURE_OPENAI_API_KEY). "
                       "Renseignez le fichier .env.")
    url = c["base"] + "/chat/completions"
    headers = {"api-key": c["key"], "Authorization": f"Bearer {c['key']}",
               "content-type": "application/json"}
    body: dict = {"model": c["model"],
                  "messages": [{"role": "system", "content": system},
                               {"role": "user", "content": user}]}
    # modèles récents (gpt-5…) : max_completion_tokens, température par défaut
    if _is_reasoning(c["model"]):
        body["max_completion_tokens"] = max_tokens
        # CLÉ : sans ça, gpt-5-mini dépense tout le budget en raisonnement interne
        # et renvoie un contenu VIDE. "minimal" = extraction rapide, pas de gaspillage.
        if reasoning_effort:
            body["reasoning_effort"] = reasoning_effort
    else:
        body["max_tokens"] = max_tokens
        body["temperature"] = 0            # déterministe pour une comparaison juste
    if force_json:
        body["response_format"] = {"type": "json_object"}

    t0 = time.time()
    try:
        out = _post(url, headers, body)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:500]
        # certains paramètres (response_format / temperature / reasoning_effort)
        # peuvent être refusés selon le déploiement : on retente sans eux.
        if e.code == 400:
            body.pop("response_format", None)
            body.pop("temperature", None)
            body.pop("reasoning_effort", None)
            try:
                out = _post(url, headers, body)
            except Exception as e2:
                raise LLMError(f"HTTP {e.code} : {detail} | retry: {e2}")
        else:
            raise LLMError(f"HTTP {e.code} : {detail}")
    except Exception as e:
        raise LLMError(f"{type(e).__name__}: {e}")
    dt = time.time() - t0

    choice = (out.get("choices") or [{}])[0]
    text = (choice.get("message", {}).get("content", "") or "").strip()
    usage = out.get("usage", {}) or {}
    METRICS["calls"] += 1
    METRICS["prompt_tokens"] += usage.get("prompt_tokens", 0)
    METRICS["completion_tokens"] += usage.get("completion_tokens", 0)
    METRICS["total_tokens"] += usage.get("total_tokens", 0)
    METRICS["seconds"] += dt
    # diagnostic clair si le modèle n'a rien renvoyé (raisonnement qui a tout mangé,
    # réponse tronquée, filtre de contenu…) au lieu d'un vague « non-JSON » plus loin.
    if not text:
        fr = choice.get("finish_reason")
        raise LLMError(
            f"Réponse vide du modèle (finish_reason={fr}, usage={usage}). "
            f"Si finish_reason='length', augmentez max_tokens ; "
            f"si ='content_filter', l'entrée a été bloquée.")
    return {"text": text, "usage": usage, "seconds": round(dt, 3)}


def complete_json(system: str, user: str, *, max_tokens: int = 1500,
                  reasoning_effort: str | None = "minimal") -> dict:
    """Call the LLM and parse its reply as JSON. Returns {data, usage, seconds}.
    Tolerant: strips code fences and extracts the first JSON object/array."""
    res = complete(system, user, max_tokens=max_tokens, force_json=True,
                   reasoning_effort=reasoning_effort)
    txt = res["text"]
    data = _parse_json(txt)
    return {"data": data, "usage": res["usage"], "seconds": res["seconds"], "raw": txt}


def _parse_json(txt: str):
    t = txt.strip()
    if t.startswith("```"):
        t = t.strip("`")
        if t[:4].lower() == "json":
            t = t[4:]
        t = t.strip()
    try:
        return json.loads(t)
    except Exception:
        pass
    # récupère le premier objet / tableau JSON présent dans le texte
    for opener, closer in (("{", "}"), ("[", "]")):
        i, j = t.find(opener), t.rfind(closer)
        if 0 <= i < j:
            try:
                return json.loads(t[i:j + 1])
            except Exception:
                continue
    raise LLMError(f"Réponse LLM non-JSON : {txt[:200]}")


def selftest() -> dict:
    """Quick connectivity check — used by GET /llm/selftest."""
    try:
        r = complete("Tu réponds en JSON.", 'Réponds exactement {"ok": true}.', max_tokens=20)
        return {"ok": True, "reply": r["text"][:120], "seconds": r["seconds"],
                "model": _cfg()["model"]}
    except Exception as e:
        return {"ok": False, "error": str(e)[:300], "model": _cfg()["model"]}
