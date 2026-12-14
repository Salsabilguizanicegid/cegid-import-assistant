# Assistant d'import Cegid — projet unifié (règles + LLM)

Un seul projet, **deux versions complètes et indépendantes** de l'assistant
d'import, plus un **banc de comparaison** et un **rapport**.

```
cegid_import_assistant/
├── v1_rules/                  Version 1 — validation/correction par RÈGLES (déterministe)
├── v2_llm/                    Version 2 — validation/correction par LLM (Azure gpt-5-mini)
├── bench/                     Banc de comparaison (rejoue les mêmes fichiers sur les 2)
├── RAPPORT_COMPARAISON.html   Rapport prêt à lire (temps, coût, qualité)
└── README.md                  Ce fichier
```

Les deux versions partagent la **même interface web** et les **mêmes endpoints** :
seule la logique interne (le « cerveau ») change. C'est ce qui rend la comparaison juste.

## Lancer une version

Chaque version est autonome. Dans un terminal :

```bash
# Version RÈGLES (aucune dépendance externe, hors-ligne)
cd v1_rules
python rest_api.py                      # http://localhost:8000

# Version LLM (nécessite le .env Azure rempli dans v2_llm/)
cd v2_llm
python rest_api.py                      # http://localhost:8000
```

Pour les faire tourner **en même temps**, change le port de l'une :
`uvicorn rest_api:app --port 8001`.

> La v2 appelle **réellement** Azure OpenAI. Vérifie d'abord la connexion :
> `http://localhost:8000/llm/selftest`.

## Comparer les deux versions

```bash
cd bench
python bench.py
```

Cela rejoue les mêmes fichiers (`data/`) sur les deux versions et produit :
- un **tableau** dans le terminal (temps, tokens, coût, précision/rappel/F1) ;
- un **rapport HTML** avec les chiffres **réels** mesurés sur ta machine.

Réglages en haut de `bench/bench.py` : la liste `FILES` et surtout le **tarif Azure**
(`PRICE_INPUT_PER_M` / `PRICE_OUTPUT_PER_M`).

## Rapport déjà inclus

`RAPPORT_COMPARAISON.html` contient une première comparaison :
- **temps règles** : mesuré réellement (~1 ms/fichier) ;
- **coût LLM** : estimé à partir de la taille réelle des prompts ;
- **temps LLM** : estimé (à confirmer en lançant le banc, qui le mesure en direct) ;
- une **comparaison qualitative** (exactitude, déterminisme, souplesse, maintenance…)
  et une **synthèse**.

## En bref

| | v1 — Règles | v2 — LLM |
|---|---|---|
| Exactitude | déterministe, exacte | probabiliste |
| Temps | ~1 ms | quelques secondes |
| Coût | 0 | tokens à chaque appel |
| Force | contrôles structurés, checksum | compréhension, explications |

Piste recommandée : une approche **hybride** — les règles valident/corrigent,
le LLM sert d'interface de compréhension et d'explication.
