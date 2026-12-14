# Cegid Tax — Universal Import Assistant (POC)

A proof of concept for a **conversational import assistant** for Cegid Tax
Ultimate. Instead of guessing the right import and its exact format, the user
describes what they want in plain words; the assistant identifies the import,
shows the expected template, checks the file **before** submitting it, helps fix
structural issues, highlights data errors, and triggers the import — always
under the user's confirmation.

This POC covers the full journey up to a successful import. The interactive
correction of data errors (the red/orange cells) is the next part.

---

## Architecture in one sentence

**One core of business logic (`core/`) exposed through two facades:** a **REST
API** (`rest_api.py`, used by the web chat UI) and a real **MCP server**
(`mcp_server.py`, tools an AI agent can call). Same logic, no duplication.

The system is **data-driven**: every import type is a single JSON file in
`schemas/`. *Adding a new import = dropping in a file* — no code change.

```
                       ┌─────────────────────┐
   Web chat UI  ─────► │   rest_api.py (REST) │ ─┐
                       └─────────────────────┘  │
                                                 ├─►  core/  (all the logic)
                       ┌─────────────────────┐  │      registry · parsing ·
   AI agent     ─────► │  mcp_server.py (MCP) │ ─┘      reconcile · structure ·
                       └─────────────────────┘         validation · schemas
```

> The web demo runs entirely on REST. The MCP server is functional but not used
> by the demo — it is the agentic-ready face of the same core.

---

## Requirements

- **Python 3.10+**
- The packages listed in `requirements.txt` (FastAPI, Uvicorn, pandas,
  openpyxl, rapidfuzz, mcp, python-multipart, pytest).

## Installation

```bash
# 1. Unzip and enter the folder
unzip import_server.zip
cd import_server

# 2. (recommended) create a virtual environment
python -m venv .venv
#    Windows (PowerShell):  .venv\Scripts\Activate.ps1
#    macOS / Linux:         source .venv/bin/activate

# 3. install dependencies
pip install -r requirements.txt
```

> **Windows tip:** if `python -m venv` fails with a *Permission denied* error,
> the project is probably under `Downloads` or a path with spaces. Move it to a
> simple path (e.g. `C:\projets\import_server`) and retry. The virtual
> environment is optional — you can also just `pip install -r requirements.txt`
> and run the commands below directly.

---

## Run

### Web chat interface (main demo)

```bash
python rest_api.py
```

Then open **http://localhost:8000/**

- `http://localhost:8000/`      → the chat interface (the demo)
- `http://localhost:8000/docs`  → interactive API documentation

### MCP server (for an AI agent / Claude Desktop)

```bash
python mcp_server.py                 # stdio transport
# MCP_TRANSPORT=sse python mcp_server.py   # HTTP/SSE transport
```

### Terminal walkthrough (no server needed)

```bash
python chatbot_part1.py --demo       # scripted
python chatbot_part1.py              # interactive
```

### Tests

```bash
python -m pytest -q                  # 43 tests
```

---

## How to test the chat interface

Start the server (`python rest_api.py`) and open http://localhost:8000/.

1. **Fuzzy search.** Type a description or even a typo — e.g. `mecena` — and the
   assistant suggests the right import (`2069RCI-IV`). Click it.
2. **Template.** The expected template appears (25 columns, types, required
   fields marked with ★). The upload area unlocks only now.
3. **Happy path — successful import.** Drop `data/2069RCI-IV_corrected.csv`.
   Structure OK → validation OK → click **Confirm import**.
4. **Reconciliation + error cells.** Reset by re-selecting an import at the top,
   then drop `data/2069RCI-IV_complexe.csv`. This file has **several columns
   reordered** and **some renamed** (including an ambiguous `Bénéficiaire`). The
   assistant:
   - offers **candidate column buttons** so you pick the right match (e.g. for
     `Bénéficiaire`, choose `Bénéficiaire - Dénomination`),
   - **auto-reorders** the columns to the template order,
   - fills the table and **highlights the bad cells in red (errors) and orange
     (warnings)**.

Sample files in `data/`: `2069RCI-IV_corrected.csv` (clean), `…_complexe.csv`
(reordered + renamed + value errors), `…_With_errors.csv`, `…_a_reconcilier.csv`.

---

## What the assistant does (the 5-step journey)

1. **Selection** — resolve the user's wording to an import (fuzzy, typo-tolerant).
2. **Template** — display the expected empty template; unlock the upload.
3. **Check / reconciliation** — on upload, before filling the table:
   - column **order** is fixed automatically;
   - a column whose **name** isn't an exact match is offered as a **choice** —
     the assistant lists candidate template columns and the user clicks the right
     one (useful when several columns look alike, e.g. the `Bénéficiaire - …`
     fields);
   - **missing** / **extra** columns are reported.
4. **Validation** — the content is validated (types, dates, coded fields,
   lengths, conditional required rules); bad cells are shown in **red** (blocking
   errors) and **orange** (warnings).
5. **Correction** — the assistant guides the fix (see below).
6. **Import** — offered only when valid, and **only on the user's confirmation**
   (human-in-the-loop). The assistant never imports on its own.

### Error correction — two phases (fast by design)

Once the table shows red (errors) and orange (warnings) cells, correction runs in
two phases so the user clicks as little as possible.

The table with red/orange cells is shown first, with a count of errors and
warnings. The assistant then shows a **structured recap of exactly what it will
change**, and the user decides: **« Corriger »** applies it, **« Annuler »**
changes nothing and blocks the import (until **« Modifier »**). Correction then
runs in two phases.

At any point the user can press **« Modifier »** to undo a mistaken import and
start over — and once a file is uploaded, the import list at the top is locked
so it can't be re-picked mid-process. Column-name matches are grouped into a
single message.

**Phase 1 — automatic.** The assistant fixes everything unambiguous by itself and
then posts a single message describing what it changed:
- totals/empty rows removed;
- amounts normalised (« 1 000 € » → « 1000 »);
- over-long values truncated;
- compound street numbers reduced to the first number (« 14-16 » → « 14 »);
- **legal forms converted to their reference code by understanding the wording**
  (« Association » → ASS, « Fondation reconnue d'utilité publique » → FDT,
  « Association déclarée d'insertion par l'économie » → ADE …), for the
  Bénéficiaire **and** Intermédiaire columns together.

After phase 1 the assistant posts a **structured recap** of what it changed and
asks the user to confirm again (**« Corriger les erreurs »**) before phase 2.

**Phase 2 — the user chooses** only the genuinely ambiguous case: the *Type de
voie* field. RUE / AVENUE / BOULEVARD / CARREFOUR are all treated the same — the
user picks a B/T/Q code (Bis/Ter/Quater) or empties the value, and the choice is
applied to Bénéficiaire and Intermédiaire at once. Then the import is offered.

Endpoints: `POST /imports/{type}/corrections/auto` (phase 1, returns the summary
+ the remaining manual choices); `POST /imports/{type}/corrections/apply` (a
single choice, re-validated); `POST /imports/{type}/import-rows`.

Test files: `data/2069RCI-IV_correct.csv` (already clean → straight to import)
and `data/2069RCI-IV_complexe.csv` (renamed/reordered columns, varied
association/foundation wordings, compound numbers, amounts with €, a totals row).

### Confirmed product rules built into the engine
- `N°SIREN ou RNA` is **not type-validated** (association IDs starting with `W…`
  are accepted).
- *Type de voie* is **not the street type**: it is the 1-character repetition index
  of the street number (`B` Bis / `T` Ter / `Q` Quater), usually empty.
  The product truncates first, then checks: `BOULEVARD` → `B` (valid),
  `CARREFOUR` → `C` (**known product anomaly, tolerated**), `RUE` → `R` (**not
  allowed → error**).
- A donation line exists as soon as **Montant des dons** is filled; the product
  then requires Date, Dénomination, Voie, Code postal and Commune on that row
  ("… est obligatoire suite à la saisie de(s) champ(s) Montant des dons").

---

## What's real vs. simulated

**Real:** the whole conversation, fuzzy search, structural check, column
reconciliation, content validation, and error highlighting.

**Simulated:** the final write. The import does **not** yet push data into the
real Cegid Tax Ultimate — that is the identified integration point. On the data
side, `2069RCI-IV` is a complete import type (25 columns); the others are
lightweight stubs so the fuzzy search has realistic alternatives.

---

## Project structure

```
import_server/
├── core/                      # all business logic (no framework) — reused by both facades
│   ├── registry.py            # data-driven schema loading + fuzzy search / resolve
│   ├── schemas.py             # empty template table + full schema
│   ├── parsing.py             # CSV + Excel parsing, encoding detection
│   ├── reconcile.py           # column reconciliation (order + name candidates)
│   ├── structure.py           # structural pre-check (Condition 1)
│   ├── validation.py          # data validation engine
│   ├── corrections.py         # group errors + apply fixes (correction loop)
│   └── sessions.py            # in-memory session state
├── schemas/                   # one JSON per import type (add a type = drop a file)
│   ├── 2069RCI-IV.json        # complete import (25 columns) — the demo target
│   ├── BALANCE-MONO.json      # stubs so search/resolve is realistic
│   ├── BALANCE-MULTI.json
│   ├── ECRITURES.json
│   ├── _reference_tables.json # shared code tables (btq, country ISO, currencies…)
│   └── _first_attempt_errors/ # recorded product errors (for the correction demo)
├── rest_api.py                # REST facade (FastAPI) — serves the chat UI at /
├── mcp_server.py              # MCP facade (FastMCP) — tools for an AI agent
├── web/index.html             # the chat interface
├── chatbot_part1.py           # terminal walkthrough (--demo / interactive)
├── data/                      # sample CSV files to test with
├── tests/                     # 43 tests (pytest)
├── requirements.txt
└── README.md
```

## Endpoint ↔ MCP tool mapping (same core behind both)

| Journey step        | REST endpoint                          | MCP tool               |
|---------------------|----------------------------------------|------------------------|
| List imports        | `GET /imports`                         | `list_imports`         |
| Resolve name        | `POST /imports/resolve`                | `resolve_import`       |
| Fuzzy search        | `GET /imports/search?q=`               | `search_imports`       |
| Template            | `GET /imports/{type}/schema`           | `get_import_template`  |
| Reconcile columns   | `POST /imports/{type}/reconcile`       | `reconcile_columns`    |
| Structural check    | `POST /imports/{type}/check`           | `check_file_structure` |
| Apply mapping+validate | `POST /imports/{type}/finalize`     | —                      |
| Plan corrections    | (in `finalize` response)               | `plan_corrections`     |
| Apply a correction  | `POST /imports/{type}/corrections/apply` | —                    |
| Import corrected    | `POST /imports/{type}/import-rows`     | —                      |
| Validate            | `POST /imports/{type}/validate`        | `validate_file`        |
| Final import (file) | `POST /imports/{type}/import`          | `import_file`          |

## Import SOCIETES (Portefeuille) — 59 colonnes

Second type d'import, branché sur le même moteur data-driven que 2069RCI-IV
(il suffit d'avoir déposé `schemas/SOCIETES.json` pour qu'il apparaisse dans la
liste). Colonnes obligatoires : **Code, Raison sociale, SIRET, Pays, Référentiel**.

Règles propres à SOCIETES :
- **SIRET** : 14 chiffres + contrôle de Luhn. Espaces → avertissement
  (normalisé automatiquement) ; texte type « N/A » → erreur bloquante.
- **Pays** : code ISO (FR, DE, …). Un libellé (« FRANCE ») devient une erreur
  proposée en **choix** (candidats classés, FR en tête).
- **Code vide** / **SIRET invalide** : non réparables automatiquement → la carte
  de choix propose **Supprimer la ligne** (la ligne invalide n'est pas importée,
  conformément au guide CTU).
- Une première ligne marqueur `#SOCIETES` (si présente par erreur) est ignorée.

Jeux de test : `data/SOCIETES_correct.csv` (30 lignes valides) et
`data/SOCIETES_complexe.csv` (SIRET à espaces, SIRET « N/A », Pays en toutes
lettres, Code vide, colonnes renommées/permutées, ligne TOTAL).

## F8b — Base de données simulée (Sociétés)

Après validation/correction et **avant l'import final**, le fichier est comparé
à une base persistante (`data/db_SOCIETES.json`, clé = SIRET 14 chiffres). Chaque
société est classée : **nouvelle** (absente), **modifiée** (présente mais des
champs diffèrent — les écarts exacts sont affichés) ou **identique** (déjà à jour).

Le client sélectionne ce qu'il importe (nouvelles + modifiées pré-cochées,
identiques décochées ; tout sélectionner / désélectionner / individuel). Une
sélection vide bloque l'import. À la confirmation : les nouvelles sont insérées,
les modifiées **écrasent** l'enregistrement (aucun historique), et rien n'est
dupliqué. Récap final : ajoutées / mises à jour.

La base démarre **vide** (version 0) et grandit à chaque import. Endpoints
(remplaçables par le vrai endpoint sans toucher au pipeline) :
`POST /imports/{type}/db/records` (lookup), `/db/compare`, `/db/commit`,
`/db/reset` (remise à zéro pour les tests).

Jeux de test : `data/SOCIETES_v1.csv` (15 sociétés — première insertion) puis
`data/SOCIETES_v2.csv` (5 identiques, 5 modifiées, 5 nouvelles).

## Assistant IA (LLM) — questions en langage libre

En plus du parcours d'import guidé (déterministe, inchangé), l'utilisateur peut
**poser des questions libres** dans le chat (« c'est quoi un SIRET ? », « pourquoi
ces erreurs ? », « combien de sociétés dans la base ? »). Les questions sont
routées vers un **assistant** ; les commandes d'import continuent d'emprunter le
flux déterministe.

L'assistant est **contextuel** : le serveur lui transmet la situation réelle
(type d'import, colonnes obligatoires, règles, nombre d'erreurs + exemples, taille
de la base…), pour des réponses précises à la situation de l'utilisateur.

### Sans clé API (par défaut)
Un **mode de secours intégré** répond à partir de la connaissance du produit et
du contexte réel. Aucune configuration n'est nécessaire — pratique pour la démo.

### Avec un vrai LLM (optionnel)
Définir des variables d'environnement **avant** de lancer le serveur. Rien
d'autre à changer dans le code.

```bash
# Anthropic (Claude)
export ANTHROPIC_API_KEY=sk-ant-...
export LLM_MODEL=claude-3-5-sonnet-20241022      # optionnel

# OpenAI
export OPENAI_API_KEY=sk-...
export LLM_MODEL=gpt-4o-mini                      # optionnel

# OpenAI-compatible / Azure / Ollama (local)
export LLM_PROVIDER=openai
export LLM_API_KEY=...
export LLM_BASE_URL=https://mon-endpoint/v1
export LLM_MODEL=mon-modele
```

Vérifier la configuration : `GET /llm/status`. Le routage, le contexte et
l'interface restent identiques ; seule la source des réponses change (le champ
`source` vaut `"llm"` ou `"fallback"`). En cas d'erreur réseau/quota, l'assistant
bascule automatiquement sur le mode de secours.

### Réponses approfondies et contextuelles
L'assistant comprend **toute formulation** (directe, vague, familière, mal
orthographiée) et répond sur :
- le **contenu du fichier** : nombre de lignes/colonnes, liste des colonnes,
  colonnes obligatoires, **valeurs et répartitions** d'une colonne (« répartition
  par pays », « valeurs de Référentiel »), **recherche d'une société** (par code
  ou SIRET), filtres (« combien de sociétés en Allemagne ? ») ;
- les **règles métier** (SIRET, APE/NAF, Pays, Référentiel, Code) ;
- les **erreurs** du fichier (combien, quelles colonnes, pourquoi, comment corriger) ;
- l'**état de la base**.

Hors sujet (cuisine, sport, météo…) : l'assistant **décline poliment** et
propose de revenir à l'import. Le serveur transmet un contexte riche (schéma
complet, échantillon de lignes, erreurs détaillées, base) pour des réponses
précises — y compris sans clé API (le mode de secours calcule les réponses
directement depuis vos données).

### L'assistant aide aussi à CORRIGER
En plus des réponses, l'assistant participe à la correction. Au moment de la
validation, un bouton **« ✨ Corriger avec l'assistant »** (ou la phrase « corrige
mes erreurs ») applique en un clic toutes les corrections **sûres** —
normalisations (SIRET, montants) et codes évidents (ex. « FRANCE » → FR,
« ALLEMAGNE » → DE) — puis **explique** ce qui a été fait et laisse au flux manuel
habituel les seules décisions qui reviennent au client (SIRET invalide, Code
manquant, code ambigu). Rien de destructif n'est fait automatiquement : aucune
ligne n'est supprimée sans votre accord.

Endpoint : `POST /imports/{type}/assist/fix`. La correction reste **sûre et
déterministe** (le LLM ne sert qu'à expliquer et à choisir les cas évidents via
un seuil de similarité) ; le flux de correction manuel d'origine est conservé
tel quel.

> Remarque POC : la validation et l'application des corrections restent
> **déterministes**. Le LLM apporte le langage naturel (réponses + explications)
> et le confort (tout corriger d'un clic), sans jamais inventer de données.
