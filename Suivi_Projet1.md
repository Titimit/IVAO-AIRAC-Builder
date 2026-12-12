# Document de synthèse — Projet d’aide au relevé AIRAC (IVAO France / Aurora)

Ce document fait le point sur l’ensemble du projet depuis le début de nos échanges : le contexte, l’architecture retenue, le cheminement étape par étape, les pistes écartées (avec leurs raisons) et l’état actuel de l’outil.

---

## 1. Contexte, problématique et objectif

- **Cadre :** Membre du réseau virtuel **IVAO**, au sein du département **ATC Opérations** de la division France.
- **Tâche ciblée :** À chaque nouveau cycle **AIRAC** (tous les 28 jours), mettre à jour les fichiers secteurs du logiciel de contrôle virtuel **Aurora** à partir du PDF d’amendement de l’AIP France publié par le **SIA**.
- **Méthode manuelle initiale :** Parcourir l’intégralité du PDF page par page (de ~250 à près de 800 pages selon les cycles), repérer visuellement les modifications mises en avant et les retranscrire à la main dans un fichier Excel synthétique.
- **Objectif du projet :** Générer plus facilement ce document de synthèse pour éviter la lecture manuelle intégrale du PDF, tout en gardant un **outil d’aide à la décision** : la relecture et la vérification humaines restent prévues et assumées.

---

## 2. Choix d’architecture initial : pistes étudiées et arbitrages

Dès le départ, plusieurs approches ont été comparées avant d’écrire le code :

| Piste envisagée | Statut | Pourquoi ce choix / pourquoi écartée |
| :--- | :--- | :--- |
| **Développer et entraîner une IA dédiée** *(idée initiale)* | **Écartée** | Disproportionnée pour ce besoin : entraîner ou *fine-tuner* un modèle demande beaucoup de données annotées, du temps et des compétences spécifiques, alors que les changements sont signalés visuellement (détectables par règles) et qu’un LLM existant suffit pour synthétiser. |
| **Comparer des sources structurées (eAIP HTML/XML, AIXM)** | **Non explorée** | Proposée en piste n°1 comme option théoriquement la plus fiable (diff automatique entre deux cycles), mais non retenue lors de l’arbitrage en faveur d’un travail direct sur le PDF via l’approche hybride. |
| **Extraction 100 % par règles déterministes** | **Insuffisante seule** | Permet de repérer et découper fiablement les zones modifiées du PDF, mais produit du texte brut difficile à lire sans étape de synthèse. |
| **Approche hybride : Script de filtrage + LLM + Relecture humaine** | **Retenue** | Combine la fiabilité du code pour filtrer le PDF, la capacité d’un LLM existant à synthétiser les changements dans un Excel, et le contrôle humain final. |

---

## 3. Cheminement chronologique étape par étape

### Étape 1 — Première approche générique, puis recalibrage sur la réalité du SIA

- **Ce qui a été fait au départ :** Sans avoir vu le PDF, deux scripts génériques Python utilisant **PyMuPDF** (`diagnostic.py` et `extract_modifs.py`) ont été proposés pour inspecter les couleurs de texte, les barres vectorielles et les annotations.
- **Apport déterminant :** Partage de **deux captures d’écran** (tableau des organismes militaires `EMAAE` et tableau `SIV NICE`) ainsi que d’un **guide de 3 pages sur l’amendement AIRAC 13/2026** (248 pages, effectif le 24 DEC 2026).
- **Ce que cela a changé :**
  - Identification de la structure réelle du PDF : **Bulletin de mise à jour** en début de fichier (index maître listant les pages à insérer et à supprimer, dont les `NIL`), registre `GEN 0.2`, checklist `GEN 0.4` (à ignorer car elle mêle les dates d’anciens cycles), puis pages modifiées (incluant des versos blancs et des pages « en regard » inchangées).
  - Séparation nette entre deux types de pages : les **cartes (AD 2 / IAC)** qui résument elles-mêmes leur changement en pied de page (`AMDT XX/YY CHG : ...`) et les **pages texte / tableaux** (colonnes FR/EN, barre verticale + flèche `←` dans la marge gauche).
- **Piste non retenue à cette étape :** L’utilisation telle quelle des deux scripts génériques (`diagnostic.py` / `extract_modifs.py`) a été abandonnée pour concevoir un script spécifique au format SIA.

### Étape 2 — Diagnostic technique sur `airac.pdf` et premier prototype d’extraction

- **Obstacles techniques rencontrés et corrigés :**
  - Lancement via le bouton Play de VS Code sans passer le chemin du PDF en argument (`Usage: python script.py...`) → ajout d’une détection automatique du PDF dans le dossier `IVAO_AIRAC_Builder`.
  - `FutureWarning` sur `import fitz` avec Python 3.14 → migration vers `import pymupdf`.
- **Découvertes clés du diagnostic (`diagnostic_structure.txt` et `recap_cartes.csv`) :**
  - Les **16 cartes de Villacoublay (`LFPV`)** du cycle 13/2026 ont été extraites dès le premier essai. Un faux positif sur le code OACI (`LFPO` capturé sur 2 pages car cité dans une remise de gaz) a été repéré et corrigé en priorisant la mention `AD 2 LFxx`.
  - Les barres de changement SIA sont en réalité des **rectangles pleins noirs sans contour (`color=None`, largeur `~1.4 pt`)**, ce qui permet de les distinguer nettement des bordures de tableaux (`0.2 pt`).
  - Les flèches `←` utilisent la police `Symbol`.
  - Les lignes horizontales de tableaux permettent de reconstituer une case complète (titre + coordonnées + limites verticales + fréquences, comme sur `SIV NICE`).
  - Présence d’une balise invisible en texte blanc (`~~~eaip-amdt~~~A-2026-13`) permettant de confirmer qu’une page appartient bien au cycle courant (et d’écarter les pages « en regard » non modifiées).
- **Livrable intermédiaire produit :** Un premier script complet générant `1_bulletin.csv`, `2_modifs_extraites.csv` et `3_controle_visuel.pdf`.

### Étape 3 — Retour sur la lisibilité, intégration du cycle 12/2026 et passage à Excel (`.xlsx`)

- **Retour sur le prototype :**
  - **`3_controle_visuel.pdf` validé** : utile pour voir concrètement ce que le script détecte ou rate.
  - **`1_bulletin.csv` et `2_modifs_extraites.csv` jugés trop bruts et peu lisibles** (affichage `.csv` dans VS Code et textes copiés-collés sans résumé).
- **Nouvel apport :** Partage d’un **guide détaillé de 9 pages sur l’amendement AIRAC 12/2026** (776 pages, 134 cartes, effectif le 26 NOV 2026, avec l’exemple complet de refonte à Perpignan `LFMP`).
- **Règles métier intégrées grâce au 12/2026 :**
  - Prise en compte du vocabulaire SIA des pieds de page (`FREQ`, `VAR`, `QFU`, `HLDG`, `MSA`, `MNM/OCH`, `1ère édition`, `Renommage`, `normalisation`, `Révision`).
  - Pré-classement **Important / Routine / À vérifier** (ex. `VAR.` ou `normalisation` seuls → *Routine*).
  - Repérage des **refontes d’aérodromes** (combinaison de créations et suppressions `NIL`, comme sur `LFMP`).
  - Mise à part des **pages sans marqueur** (rééditions liées à des décalages de pagination, ex. longues suites `ENR 5.1`).
  - Déduplication FR/EN lorsque les deux colonnes changent au même endroit, tout en conservant l’anglais s’il change seul.
- **Pistes proposées et arbitrages à cette étape :**
  - *Format de sortie :* **Abandon des `.csv` bruts** au profit d’un fichier Excel formaté **`.xlsx`** (via `openpyxl`), avec filtres et codes couleurs.
  - *Organisation du classeur :* Choix entre un **onglet unique** chronologique et **3 onglets séparés** → **3 onglets retenus** (`1_Vue_Ensemble`, `2_Cartes_AD2`, `3_Textes_GEN_ENR_AD`).
  - *Périmètre de l’IA :* Décision de **ne pas faire résumer les cartes AD 2 par l’IA** (la note `CHG` du SIA étant déjà concise et officielle, passer par un LLM risquerait de la déformer) et de concentrer l’IA uniquement sur l’onglet 3 (textes et grands tableaux).
  - *Ordre de développement :* Choix de **valider d’abord le fichier Excel seul**, puis de brancher l’IA dessus, plutôt que de tout intégrer en une seule fois.
  - *Fournisseur d’API IA :* Choix proposé entre **Google Gemini** (offre gratuite via Google AI Studio), **OpenAI (GPT)** et **Anthropic (Claude)** (payants à l’usage). **Google Gemini a été retenu** pour son adéquation au projet et son coût nul.
- **Obstacles rencontrés sur le gros cycle `airac2.pdf` (12/2026) et corrigés :**
  - Erreur `openpyxl.utils.exceptions.IllegalCharacterError` sur le mot `Révision`, causée par des caractères de contrôle invisibles présents dans le PDF → ajout d’une fonction de nettoyage systématique (`xls_safe`).
  - Ajout d’un menu interactif dans le terminal permettant de choisir entre plusieurs PDF présents dans le dossier (`1`, `2`, ou `A` pour tous).
- **Validation :** Rendu global du fichier Excel validé avant le passage à l’IA.

### Étape 4 — Branchement de Google Gemini sur l’onglet 3

- **Ce qui a été mis en place :**
  - Installation du SDK `google-genai` et gestion de la clé API stockée localement dans un fichier `.env` (demandée une seule fois).
  - Envoi des blocs de l’onglet 3 **par lots de 20 (`BATCH_SIZE = 20`)** avec sortie structurée JSON (`Pydantic`) pour respecter les quotas gratuits et garder un format strict.
  - Prompt métier spécialisé **AIP France / IVAO Aurora** : résumer en 1 à 2 phrases concrètes, mettre en avant fréquences / limites verticales / identifiants, résumer les longues listes de coordonnées sans les recopier, **ne jamais deviner l’ancienne valeur**, et affiner la nature et l’importance (`Important` / `À vérifier` / `Routine`).
  - Création d’un **cache local (`cache_ia_airac.json`)** sauvegardant chaque bloc déjà résumé pour éviter de relancer inutilement les appels réussis.
- **Obstacles rencontrés :**
  - **Erreur `404 NOT_FOUND`** sur `gemini-2.5-flash` (modèle fermé aux nouvelles clés API) → remplacement du nom de modèle figé par une **détection automatique des modèles autorisés sur la clé (`list_candidate_models`)** avec bascule automatique en cas de 404.
  - **Test réussi sur `airac.pdf` (13/2026 — 124 blocs en 7 lots)** : la génération a fonctionné et le rendu est validé comme base.
  - **Incident relevé en exécution :** Le **lot 5** a échoué avec une erreur **`503 UNAVAILABLE`** (pic de charge temporaire sur les serveurs Google, remonté sur `gemini-3.8-flash` dans le log). Ce cas n’est pas encore géré automatiquement en réessai dans le code actuel.

---

## 4. État actuel du projet (ce qui fonctionne aujourd’hui)

À partir d’un ou plusieurs PDF d’amendement AIRAC placés dans le dossier du projet, le script `mainV3.py` produit automatiquement :

1. **`Synthese_AIRAC_XX_YYYY.xlsx`** composé de 3 onglets :
   - **`1_Vue_Ensemble`** : métadonnées du cycle, compteurs, focus par aérodrome AD 2 (avec détection de refontes) et répartition par chapitre AIP.
   - **`2_Cartes_AD2`** : cartes créées, modifiées (avec note `CHG` nettoyée) et supprimées (`NIL`), classées par nature et importance, avec colonne `Statut Aurora`.
   - **`3_Textes_GEN_ENR_AD`** : modifications des textes et tableaux (plus suppressions `NIL` et pages de pagination isolées en bas), avec colonne `Synthèse IA du changement` (via Gemini) et `Extrait brut du PDF` conservé pour vérification.
2. **`Controle_Visuel_AIRAC_XX_YYYY.pdf`** : sous-ensemble du PDF d’origine avec toutes les zones détectées encadrées visuellement.
3. **`cache_ia_airac.json`** et **`.env`** : cache des résumés déjà produits et stockage local de la clé API.

---

## 5. Points déjà identifiés pour la suite

- **Gestion des erreurs temporaires (`503 UNAVAILABLE`) et reprise des lots échoués :** ajouter des réessais automatiques (avec délai d’attente ou bascule sur un modèle de secours) ainsi qu’une relance simple des blocs non résumés.
- **Affinage de la détection PDF :** ajuster au besoin les zones où le contrôle visuel montrerait des oublis ou des faux positifs.
- **Prochaines évolutions à définir** pour aller plus loin dans le projet.