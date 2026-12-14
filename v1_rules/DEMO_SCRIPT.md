# Script de démonstration — V1 augmentée (assistant LLM)

But : montrer à l'équipe, en direct, que l'assistant **comprend une demande en
langage libre et AGIT sur le fichier**, en réponse aux remarques « Collecteur
augmenté ». Durée : ~8–10 min.

Fichier de démo : **`data/SOCIETES_demo.csv`** (conçu pour déclencher chaque
nouveauté : SIRET avec espaces, « FRANCE » en toutes lettres, `N/A`, Code vide,
ligne `TOTAL`, sociétés étrangères, APE invalide, colonnes permutées…).

---

## 0. Avant la réunion (2 min)

```bat
cd cegid_import_assistant\v1_rules
.venv\Scripts\activate
python rest_api.py
```
- Ouvre **http://localhost:8000**.
- Vérifie le LLM : **http://localhost:8000/llm/selftest** doit répondre `{"ok": true}`.
  (S'il répond `ok:false`, la démo marche quand même en mode secours, mais le vrai
  intérêt est avec le LLM — vérifie le `.env`.)
- Garde `data/SOCIETES_demo.csv` sous la main (tu peux l'ouvrir 5 s dans Excel
  pour montrer à quel point il est « sale » avant de commencer).

> Astuce : zoome le navigateur à ~110 % pour que la salle voie bien le chat.

---

## 1. Le point de départ (30 s)

Ouvre `SOCIETES_demo.csv` dans Excel et commente : *« Voilà un fichier client
réaliste : des SIRET avec des espaces, des pays écrits "FRANCE", un "N/A", un code
manquant, une ligne TOTAL, deux sociétés étrangères, des colonnes dans le
désordre… Normalement, c'est une demi-journée de nettoyage à la main. »*

---

## 2. Déposer le fichier (1 min)

1. Dans le chat, écris : **`je veux importer des sociétés`** → le modèle s'affiche.
2. Dépose **`SOCIETES_demo.csv`**, clique **Importer**, puis **Valider les
   correspondances**.

**Ce que tu montres :** *« Sans que je fasse quoi que ce soit : les colonnes en
désordre (Nom avant Code) sont réalignées, la ligne `#SOCIETES` et la ligne
`TOTAL` sont écartées. Il reste 20 sociétés. »*

---

## 3. « Je parle, l'outil répond » — diagnostic (1 min)

Tape, en langage naturel :

> **Mon fichier est-il prêt à importer ?**

👉 Réponse en **langage métier** : nombre d'anomalies bloquantes vs recommandées,
où elles se trouvent. *Pas de code d'erreur brut.*

Puis, ciblé sur une société :

> **Qu'est-ce qui manque sur la société SOC019 ?**

👉 Il répond précisément (ex. : le SIRET manque). → *Remarque « Comprendre où on
en est ».*

---

## 4. Interroger le fichier (1 min 30)

Enchaîne trois questions — l'outil **calcule sur les vraies lignes** :

> **Combien de sociétés françaises et étrangères ?**  → 18 FR / 2 étrangères
> **Liste les sociétés de la région parisienne**      → 10 sociétés
> **Quelles sociétés ont le référentiel de TVA ?**    → 7 sociétés

→ *Remarque « Interroger le fichier ».*

---

## 5. Compléter / modifier une société (1 min 30)

> **Le SIRET de la société SOC019 est 404 833 048 00022**

👉 Il **modifie la ligne**, montre l'**avant/après**, le tableau se met à jour, et
la société n'est plus en erreur. *Il n'invente rien : il applique ce que tu dis.*

> **Pour la société SOC017, mets la ville à Nice**

👉 Même principe sur un autre champ. → *Remarques « Compléter une société » /
« Modifier une donnée ».*

---

## 6. Guider un choix (1 min)

> **La société SOC011 est en Allemagne, comment je gère le SIRET ?**

👉 Il propose **1 à 2 options** + une question courte (société purement étrangère →
SIRET vide, ou établissement en France). → *Remarque « Guider les choix ».*

---

## 7. Expliquer comment remplir (45 s)

> **Quelles colonnes sont obligatoires pour une société ?**

👉 Guide **collé au fichier** : colonnes obligatoires, codes normalisés (FR, pas
« France »), règle FR/étranger, + un **exemple de ligne réelle**. → *Remarque
« Expliquer comment remplir ».*

---

## 8. Le final : traiter en masse (2 min)

> **Corrige tout ce que tu peux et fais-moi un rapport**

👉 Il applique les corrections **sûres** puis affiche un **rapport en 3
catégories** :
- ✅ **Corrigé** (SIRET nettoyés, « FRANCE » → FR, APE reformatés…),
- 🟠 **À valider** (ex. APE `9999Z` → il propose un code, tu confirmes),
- 🔴 **Impossible** (SIRET `N/A`, clé de Luhn fausse, Code vide, SIRET étranger
  manquant) — *il est honnête sur ce qu'il ne peut pas deviner.*

Puis clique **Continuer les corrections** pour valider le cas « à valider ».

**Phrase de conclusion :** *« Le LLM comprend la demande, mais c'est le moteur de
règles qui exécute. Donc zéro invention : les SIRET et les codes restent calculés,
jamais devinés. Et l'outil dit clairement ce qu'il ne peut pas faire seul. »*

---

## 9. Récapitulatif pour la slide de fin

| Remarque de la réunion | Démontré à l'étape |
|---|---|
| Comprendre où on en est | 3 |
| Interroger le fichier | 4 |
| Compléter / modifier une société | 5 |
| Guider les choix | 6 |
| Expliquer comment remplir | 7 |
| Traiter en masse (rapport 3 catégories) | 8 |
| Corriger le format (espaces, libellés, colonnes, TOTAL…) | 2 et 8 |
| Ne pas inventer | partout |

---

## Phrases prêtes à copier (si le direct te stresse)

```
je veux importer des sociétés
Mon fichier est-il prêt à importer ?
Qu'est-ce qui manque sur la société SOC019 ?
Combien de sociétés françaises et étrangères ?
Liste les sociétés de la région parisienne
Quelles sociétés ont le référentiel de TVA ?
Le SIRET de la société SOC019 est 404 833 048 00022
Pour la société SOC017, mets la ville à Nice
La société SOC011 est en Allemagne, comment je gère le SIRET ?
Quelles colonnes sont obligatoires pour une société ?
Corrige tout ce que tu peux et fais-moi un rapport
```

## Conseils

- **Reformule** une question en direct (dis-la autrement que dans la liste) : ça
  prouve que c'est le LLM qui comprend, pas un script de mots-clés.
- Si une réponse tarde : c'est l'appel au modèle (quelques secondes), c'est normal.
- Repères du fichier de démo : **SOC019** = SIRET manquant · **SOC011** = société
  allemande · **SOC017** = Marseille · **SOC007** = APE invalide · **SOC005** =
  SIRET `N/A`.
```
