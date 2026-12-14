# V1 augmentée — l'assistant conversationnel « Collecteur augmenté »

La v1 (moteur de **règles**) garde toute sa logique déterministe (validation,
corrections, base). On a ajouté par-dessus un **assistant qui comprend le langage
libre et EXÉCUTE** sur le fichier. Principe :

1. le **LLM classe l'intention** et extrait les paramètres (quelle société, quel
   champ, quelle valeur) → il ne touche jamais aux données ;
2. **Python exécute** de façon déterministe via le moteur de règles → **aucune
   invention** (SIRET, codes et chiffres restent calculés, pas devinés) ;
3. on **revalide** et on renvoie un résultat clair (avant/après, rapport, options).

Sans clé LLM, un **classifieur de secours** (mots-clés FR) couvre les cas
catalogués : l'assistant reste utilisable en démo.

## Réponse aux remarques de la réunion

| Remarque | Intention | Ce que fait l'assistant |
|---|---|---|
| Pourquoi rejeté ? Que manque-t-il ? Prêt à importer ? | `diagnostic` | diagnostic métier : ligne, champ, **bloquant vs recommandé** (pas de code brut) |
| « Pour la société X, mets l'adresse… / le SIRET est… » | `edition` | localise la société, modifie la/les cellule(s), **avant/après**, revalide |
| Quel référentiel ? Société en Allemagne, le SIRET ? | `guidage` | **1–2 options + question courte** |
| Comment remplir ? Colonnes obligatoires ? Exemple ? | `aide_remplissage` | guide **collé au fichier** + exemple de ligne réelle |
| Corrige tout seul / corrige ce que tu peux + rapport | `correction_masse` | corrections sûres + **rapport 3 catégories : corrigé / à valider / impossible** |
| Nombre FR/étrangères, région parisienne, référentiel TVA… | `interrogation` | calcul sur les **vraies lignes** |
| Formats non catalogués, boucle rejet→réimport, refus mémorisés | transverse | fallback + **mémoire des corrections refusées** (champ `memory`) |

## Comment l'utiliser

Dans l'interface, une fois un import choisi et un fichier déposé, **tapez
directement votre demande** dans le chat :

- « Mon fichier est-il prêt à importer ? »
- « Pour la société SOC001, mets la ville à Lyon »
- « Le SIRET de SOC003 est 404 833 048 00022 »
- « Combien de sociétés françaises et étrangères ? »
- « Liste les sociétés de la région parisienne »
- « Corrige tout ce que tu peux et fais-moi un rapport »

Le tableau se met à jour en direct ; le rapport de correction s'affiche en trois
catégories ; les choix restants sont proposés avec le bouton « Continuer les
corrections ».

## Activer le vrai LLM

Copiez `.env.example` en `.env` et renseignez la clé Azure (ou OpenAI). Vérifiez
la connexion :

```
GET http://localhost:8000/llm/selftest     → {"ok": true}
GET http://localhost:8000/llm/status
```

Sans `.env`, l'assistant bascule automatiquement sur le classifieur de secours.

## Fichiers ajoutés / modifiés

- `core/assistant.py` — **nouveau** : routeur d'intention + exécuteurs.
- `core/llm.py` — appel LLM fiabilisé pour les modèles *reasoning* (gpt-5-mini :
  `max_completion_tokens`, pas de température), + `complete_json()` et métriques.
- `rest_api.py` — **nouvel endpoint** `POST /imports/{type}/assistant` (+ `/llm/selftest`).
- `web/index.html` — le chat route vers l'assistant, applique les éditions à la
  grille, affiche le rapport et les options.
- `tests/test_assistant.py` — **nouveau** : tests des intentions (mode hors-ligne).

## Architecture (inchangée au fond)

```
Utilisateur ──▶ /assistant ──▶ assistant.handle()
                                 │
                 ┌───────────────┼────────────────┐
                 ▼               ▼                ▼
          classification     exécuteurs      revalidation
          (LLM JSON ou       (règles :       (validation.py)
           secours FR)        corrections,
                              edition, query)
```
