# Version « tout LLM » (v2) — Assistant d'import Cegid

Cette version est la **jumelle** de la version « règles » (v1), destinée à être
**comparée** avec elle (temps, coût en tokens, précision). L'interface, les
endpoints et le parcours sont **identiques** ; seule la logique interne change.

## Ce qui est fait par le LLM (au lieu des règles Python)

| Étape | v1 (règles) | v2 (cette version) |
|---|---|---|
| **Validation** (détecter les erreurs) | `core/validation.py` (rapidfuzz, Luhn…) | **LLM** (`llm_engine.llm_validate`) |
| **Correction** (auto + propositions) | `core/corrections.py` | **LLM** (`llm_engine.plan_from_issues`) |
| **Comparaison base** (new/changed/identical) | `core/database.py` | **LLM** (`llm_engine.llm_compare`) |

Restent **déterministes** (volontairement, pour une comparaison juste) : la
lecture du fichier (CSV), la correspondance des noms de colonnes, le **stockage**
de la base (fichier JSON), et l'**application** mécanique d'un choix (poser une
valeur, supprimer une ligne).

Tout passe par **un seul client** : `core/llm_client.py` (Azure/OpenAI v1,
compatible gpt-5-mini). Chaque appel **mesure** le temps et les tokens
(`GET /llm/metrics`) — c'est la base du futur banc de comparaison.

## Configuration (Azure)

Le fichier `.env` est déjà renseigné pour le modèle fourni :

```
AZURE_OPENAI_API_KEY=...
AZURE_OPENAI_BASE_URL=https://<ressource>.services.ai.azure.com/openai/v1/
AZURE_OPENAI_MODEL=gpt-5-mini
```

## Lancer et tester

```bash
pip install -r requirements.txt
python rest_api.py
```
Puis : http://localhost:8000

**Vérifier la connexion au modèle d'abord** (une seule fois) :
- Ouvrir **http://localhost:8000/llm/selftest** → doit afficher `"ok": true`.
  (si `ok:false` → vérifier la clé/URL dans `.env` et la connectivité réseau.)

**Tester le parcours** (identique à la v1) : taper « sociétés », déposer
`data/SOCIETES_complexe.csv`, puis Importer → Valider → Corriger → sélection
base → import. Cette fois, **c'est le LLM** qui trouve les erreurs, propose les
corrections et compare à la base.

**Voir le coût** à tout moment : http://localhost:8000/llm/metrics
(nombre d'appels, tokens, secondes). `POST /llm/metrics/reset` pour remettre à zéro.

## Notes

- Si le modèle est injoignable, les endpoints renvoient un **502 clair**
  (« Le modèle LLM est indisponible »), pas un crash.
- Les tables de référence courtes (pays, formes…) sont fournies au modèle pour
  l'ancrer ; la nomenclature NAF (732 codes) s'appuie sur la connaissance du
  modèle (choix de coût). Ajustable dans `core/llm_engine.py`.
