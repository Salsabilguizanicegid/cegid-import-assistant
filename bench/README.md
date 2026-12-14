# Banc de comparaison — règles (v1) vs LLM (v2)

Rejoue les **mêmes fichiers** sur les deux versions et mesure **temps**, **coût
(tokens / €)** et **qualité** (accord des anomalies détectées), puis génère un
rapport HTML.

## Pré-requis

- Les deux projets présents, côte à côte par défaut :
  ```
  ...\import_server\         (v1 — règles)
  ...\import_server_llm\     (v2 — LLM, avec son .env Azure rempli)
  ...\import_bench\          (ce dossier)
  ```
- La v2 fait de **vrais appels Azure** → lance ce banc **sur ta machine**
  (le LLM est injoignable depuis le bac à sable).
- Mêmes dépendances que les projets (déjà installées si l'appli tourne).

## Lancer

```bash
cd import_bench
python bench.py
```

Chemins non standard ? passe-les en argument :

```bash
python bench.py  C:\chemin\import_server  C:\chemin\import_server_llm
```

## Ce que tu obtiens

1. Un **tableau dans le terminal** (temps, tokens, coût, précision/rappel/F1).
2. Un **rapport `rapport_comparaison.html`** (ouvre-le dans un navigateur).

## Comment lire les métriques

La version **règles (v1)** sert de **référence** (déterministe, 0 token). On
mesure la **v2 (LLM)** contre elle :

| Métrique | Sens |
|---|---|
| **TP** | anomalie trouvée par les **deux** |
| **FN** | trouvée par les règles, **manquée** par le LLM |
| **FP** | **inventée** par le LLM (absente des règles) |
| **Précision** | TP / (TP + FP) — le LLM invente-t-il des erreurs ? |
| **Rappel** | TP / (TP + FN) — le LLM rate-t-il des erreurs ? |
| **F1** | moyenne harmonique précision/rappel |

L'accord se fait sur `(colonne, type d'anomalie, valeur)` — robuste aux écarts de
numéro de ligne entre les deux moteurs.

## Réglages (en haut de `bench.py`)

- `FILES` — la liste des fichiers rejoués (dans `data/`).
- `PRICE_INPUT_PER_M` / `PRICE_OUTPUT_PER_M` — **⚠️ mets ton tarif Azure réel**
  (USD par 1M de tokens) pour que le coût estimé soit juste.

## Fichiers

- `bench.py` — orchestrateur + comparaison + rapport HTML.
- `worker.py` — lancé dans chaque projet (détecte v1/v2 tout seul). À ne pas
  lancer directement.
