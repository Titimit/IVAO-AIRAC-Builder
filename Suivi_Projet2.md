# Document de synthèse (Partie 2) — Évolution vers la Web App locale (IVAO France / Aurora)

Ce document poursuit le bilan arrêté à la fin de l’**Étape 4** (script `mainV3.py` générant un fichier Excel `.xlsx` + un PDF de contrôle visuel). Il retrace le passage vers une mini application web locale, les problèmes techniques découverts sur le gros cycle `12/2026` (`airac2.pdf`), les arbitrages effectués et l’état actuel de l’outil.

---

## 1. Étape 5 — Passage du script Excel à une Mini Web App locale (V1)

### Besoin exprimé
Transformer le script en un petit logiciel ou site web local sur Mac afin de :
- pouvoir interagir directement avec les résultats (sélection, filtrage) ;
- mieux maîtriser l’aspect visuel et éviter l’aller-retour permanent entre le terminal, Excel et un lecteur PDF.

### Pistes techniques comparées et arbitrage

| Piste envisagée | Statut | Pourquoi ce choix / pourquoi écartée |
| :--- | :--- | :--- |
| **Application Web Python avec `Streamlit`** *(initialement recommandée)* | **Écartée** | Trop rigide sur le plan visuel : pas de vrai écran scindé indépendant (tableau scrollable à gauche / PDF fixe et zoomable à droite), micro-rechargements à chaque clic et design de composants imposé. |
| **Logiciel bureau classique (`CustomTkinter` / `PyQt`)** | **Écartée** | Moins adapté pour des tableaux filtrables modernes, l’affichage fluide de pages PDF et un partage éventuel ultérieur. |
| **Mini Web App locale (`FastAPI` + HTML/CSS/JS léger)** | **Retenue** | Offre une liberté visuelle totale (vrai écran scindé, filtres instantanés, aperçu PDF zoomable) tout en restant 100 % locale, sans framework lourd (pas de Node.js/React), et lancée en un clic depuis VS Code (`web_app.py` → `http://127.0.0.1:8000`). |

### Ce qui a été mis en place pour la V1
- **Séparation propre du code :** extraction du moteur dans `airac_engine.py`, création du serveur local `web_app.py` (via `fastapi`, `uvicorn`, `python-multipart`) et de l’interface dans `static/` (`index.html`, `style.css`, `app.js`).
- **Périmètre retenu pour la V1 :**
  - Glisser-déposer du PDF + bouton « Lancer l’analyse » avec barre de progression en direct.
  - Lecture directe dans l’app (3 onglets initiaux), filtres instantanés et navigation clavier (`↑ / ↓`).
  - Aperçu PNG de la page PDF généré à la volée par PyMuPDF avec encadrement magenta affiché à droite de la ligne sélectionnée.
  - Gestion automatique des erreurs temporaires **`503 UNAVAILABLE`** (réessais + bascule sur modèle de secours) + bouton **« Relancer l’IA »** pour les blocs en échec.
  - Sauvegarde automatique de la dernière analyse dans `.sessions/last_session.json`.
- **Option volontairement écartée en V1 :** l’export Excel depuis l’interface web, la lecture se faisant désormais directement dans l’application.

---

## 2. Étape 6 — Refonte métier sur le modèle du suivi AIRAC 2612 (V2)

### Apport clé
Partage d’une capture de ton vrai fichier Excel de suivi pour l’**AIRAC 2612** (`FRAO` / `LFMM`, catégories Aurora `FIXs`, `hawy`, `Lawy`, `Prohibit`, `VORs` d’un côté et codes OACI `LFKJ`/`LFMP`/`LFMT` de l’autre, cases vertes cochées, rouge à faire, `/` non concerné, et désignations courtes orientées action).

### Incident technique réglé avant la V2
- **Erreur `ModuleNotFoundError: No module named 'fastapi'` :** suite à la mise en place de Git, le projet avait été imbriqué dans un sous-dossier `IVAO-AIRAC-Builder/` à l’intérieur de `IVAO_AIRAC_Builder/`, empêchant VS Code de trouver le `.venv`. Résolu en ouvrant directement le dossier interne, en recréant un `.venv` propre et en sélectionnant `./.venv/bin/python` comme interpréteur.

### Améliorations V2 mises en place
1. **Fiabilisation de la détection AD 2 (pages `353` et `485` de `airac2.pdf`) :**
   - Correction des faux positifs (ex. `LFKJ p.353`, page texte `AD 2 LFKJ.8/.9/.10` qui était prise à tort pour une carte sans `CHG` avec encadrement vide en bas de page).
   - Détection des tableaux `DATA` sans pied de page `CHG` (ex. **`LFMP p.485`** `POINTS / REPERES ESSENTIELS DES PROCEDURES`) via les flèches `TimesNewRomanPS-BoldMT` en marge : **`→` = Ajout** (`LACUN`, `QUQUH`, `MP004/005/006`, `MP430`) et **`←` = Suppression** (avec capture des lignes voisines quand la ligne supprimée est vide dans le tableau).
2. **Nouvelle organisation orientée Aurora :**
   - **En-Route & National (`FRAO`)** classé en `FIXs`, `VOR / NDB`, `Airways`, `Zones P / R / D`, `Espaces ATS` et `Autres`.
   - **Aéroports & Aérodromes (`AD 2`)** regroupant au même endroit **tout** ce qui concerne un terrain : cartes, tableaux `DATA`, pages texte `AD 2` et suppressions `NIL`.
   - Prompt Gemini adapté pour produire des synthèses plus courtes et orientées action, proches de ton Excel.
3. **Exclusions automatiques par défaut :** mise de côté automatique (sans appel IA) des obstacles (`ENR 5.4`), parachutage/activités (`ENR 5.5`), faune (`ENR 5.6`), héliports (`AD 3`), pages de pure pagination et cartes dont **l’unique** modification est `VAR` et/ou `normalisation` (tout en conservant la carte dès qu’un autre changement est présent).
   - *Option écartée à cette étape :* l’exclusion immédiate de l’administratif `GEN 1` / `ENR 1.10–1.11`, laissée en attente pour observation.
4. **Suppression manuelle réversible :** ajout d’un bouton **`✕`** sur chaque ligne pour nettoyer doublons ou erreurs, envoyant l’élément dans un onglet dédié **`Écartés / Supprimés`** avec bouton **`↩ Restaurer`** (et filtre `Auto` vs `Manuel`).
5. **Centrage automatique du PDF :** au clic sur une ligne, le panneau de droite scrolle automatiquement pour centrer la zone encadrée en magenta (+ correction CSS évitant la coupure à gauche au zoom > 100 %).

---

## 3. Étape 7 — Obstacles techniques majeurs découverts et résolus sur `airac2.pdf`

### A. Saturation du quota journalier gratuit Gemini (`429`)
- **Constat :** après de nombreux tests de développement successifs, l’interface restait bloquée sur `Pause quota gratuit Gemini (80s)` dès le lot 1.
- **Correctifs apportés :**
  - Augmentation de la taille des lots (`BATCH_SIZE` passé de **20 à 35 blocs**) pour réduire le nombre d’appels API.
  - Distinction entre limite par minute (pause courte de 10 s) et quota journalier épuisé → **bascule automatique vers le modèle Gemini suivant** (qui dispose de son propre quota) puis arrêt propre sans bloquer l’ouverture de l’interface si tous les modèles sont épuisés.
  - Bonne pratique adoptée : décocher la case IA pendant les tests d’extraction pure (0 quota consommé).
  - *Piste évoquée pour plus tard (non implémentée) :* ajout éventuel d’un LLM local hors-ligne via `Ollama`.

### B. Cartes civiles `© SIA` invisibles pour le script (`LFMP p.481, 507, 527`…)
- **Constat :** contrairement aux cartes militaires `© DIA`, toutes les cartes civiles `© SIA` n’apparaissaient pas car leurs polices intégrées (`Gen_Helvetica-LT-Narrow`) n’ont pas de table `ToUnicode` standard — PyMuPDF extrayait des codes binaires illisibles (`\x14\x13\x10...`).
- **Piste explorée puis écartée :** utiliser l’**OCR natif macOS (Apple Vision via `/usr/bin/swift`)** sur les bandeaux haut et bas. Testée, mais abandonnée après la découverte d’une bien meilleure solution.
- **Solution exacte trouvée :** l’inspection de l’objet `/Encoding` du PDF a révélé des tables `/Differences` utilisant des noms de glyphes `/MT<numéro>` correspondant **directement au code Unicode de la lettre** (`/MT50` = `'2'`, `/MT115` = `'s'`, etc.).
- **Sous-bug corrigé :** PyMuPDF tronquait les noms des polices gras/italique à 24 caractères (`Gen_Helvetica-LT-Narrow-`), ce qui brouillait le mot gras `CHG` en `"` ou `#`. Corrigé en résolvant la table `/MT` via les drapeaux de style (`flags` gras/italique).
- **Résultat :** décodage pur Python, instantané et exact à 100 % de toutes les cartes civiles `© SIA` (`AD 2 LFMP SID RWY15 RNAV`, `AMDT 12/26 CHG : ...`) sans OCR et sans IA.

### C. Parachutage et voltige (`ENR 5.5`, p.222/224) non filtrés et classés dans `Autres`
- **Constat :** certaines pages avaient leur colonne Référence vide dans l’interface et échappaient donc au classement et au filtre `ENR 5.5`.
- **Cause identifiée :** le SIA insère des balises invisibles au milieu des références en haut de page (`~~~LEFT~~~ENR 5.5~~~END~~~-6`).
- **Correctif :** nettoyage systématique des balises `~~~(?:LEFT|RIGHT|END)~~~` avant l’analyse des références (`EAIP_NOISE_RE`), rétablissant à la fois l’exclusion de tout `ENR 5.5` et le bon classement de tous les chapitres En-Route.

---

## 4. Étape 8 — Affinages métier et suivi opérationnel (V2.1 → V2.4)

### A. Exclusion des cartes ne faisant que reporter une fréquence (V2.1)
- **Besoin :** sur les terrains comme `LFKJ` (ou `LFPV`), des dizaines de cartes `SID / STAR / IAC` affichent uniquement `FREQ ..., normalisation/standardization`, information déjà relevée une seule fois dans le tableau `AD 2.18` (ou carte `COM`).
- **Solution (`classify_chg_redundancy`) :** exclusion automatique des cartes dont le `CHG` ne contient **que** un report de fréquence (éventuellement combiné à `VAR` / `normalisation`), tout en **conservant** les cartes `COM` ainsi que toute carte mentionnant un autre changement opérationnel (`HLDG`, `MSA`, `QFU`, `SID`, `STAR`, etc.).

### B. Séparation Aéroports Civils vs Militaire `SO` (V2.2)
- **Besoin :** ton périmètre au sein d’IVAO France couvre uniquement les terrains civils, la partie militaire relevant du département **SO**.
- **Arbitrages effectués :**
  - *Méthode de détection écartée :* se fier à la mention `© DIA` (absente sur les pages texte/NIL et ambiguë sur les terrains mixtes civil/militaire comme `LFTH`/`LFRH`).
  - *Méthode retenue :* fichier texte externe **`aerodromes_militaires.txt`** (un code OACI par ligne, pré-rempli avec la liste du ministère des Armées `COMALAT`/`ALAVIA`/`EMAAE` et modifiable librement sans toucher au code).
  - *Affichage écarté :* envoyer les bases militaires directement dans `Écartés / Supprimés`.
  - *Affichage retenu :* **onglet dédié `4. Militaire (SO)`** (sans appel Gemini par défaut sur ces terrains pour économiser temps et quota).

### C. Exclusion de `GEN 3` et externalisation des règles dans `chapitres_exclus.txt` (V2.3)
- **Besoin :** ignorer automatiquement toutes les sous-parties de `GEN 3` et pouvoir ajuster facilement la liste des chapitres ignorés dans le futur.
- **Solution :** création automatique d’un second fichier de paramétrage **`chapitres_exclus.txt`** (format `PREFIXE | Raison`, contenant par défaut `GEN 3`, `ENR 5.4`, `ENR 5.5`, `ENR 5.6`, `AD 3`, plus des exemples commentés `# GEN 1`, `# ENR 1.10`, `# ENR 1.11`).

### D. Suivi des modifications prises en compte — Onglet `Relevées ✓` (V2.4)
- **Besoin :** reproduire le fonctionnement de ton fichier Excel en pouvant cocher une modification prise en compte pour la passer en vert et la regrouper dans un onglet dédié, tout en pouvant revenir en arrière.
- **Solution :**
  - Ajout d’un bouton **`✓`** à côté de **`✕`** sur chaque ligne active (`En-Route`, `Aéroports Civils`, `Militaire`).
  - Passage de la ligne en **vert Excel (`#c6efce` / `#006100`)** tout en la conservant visible dans son onglet d’origine (avec une case optionnelle **`Masquer relevées`** dans la barre de filtres).
  - Création de l’onglet **`5. Relevées ✓`** (décalant `Écartés / Supprimés` en onglet 6), avec aperçu PDF centré et bouton **`↩ Retirer`** pour annuler une coche et remettre la ligne à son état initial.
  - Persistance immédiate dans `.sessions/last_session.json` via `POST /api/item/{uid}/check`.
  - *Option proposée et reportée :* ajout d’une colonne **Commentaire** dans l’onglet `Relevées ✓` (non retenue pour l’instant, l’application restant une aide complémentaire à ton fichier Excel d’origine).

---

## 5. État actuel de l’application

### Architecture des fichiers (`IVAO-AIRAC-Builder/`)
- **`web_app.py`** : serveur local FastAPI (point d’entrée à lancer avec `Play ▷` dans VS Code).
- **`airac_engine.py`** : moteur complet (lecture bulletin, décodeur `/MT` des cartes civiles `© SIA`, détection barres + flèches `→`/`←` + tableaux `DATA`, règles d’exclusion, enrichissement Gemini avec cache + bascule multi-modèles, rendu PNG encadré).
- **`static/index.html`**, **`static/style.css`**, **`static/app.js`** : interface web en écran scindé fixe avec aperçu PDF centré et zoomable.
- **`aerodromes_militaires.txt`** et **`chapitres_exclus.txt`** : fichiers texte de paramétrage éditables sans toucher au code.
- **`.env`**, **`cache_ia_airac.json`** et **`.sessions/last_session.json`** : clé API, cache des synthèses IA et sauvegarde locale de l’état (coches `✓` et suppressions `✕`).

### Organisation actuelle en 6 onglets
1. **`1. Vue d’ensemble`** : indicateurs du cycle, progression des relevées, focus Aéroports Civils et répartition En-Route cliquables.
2. **`2. En-Route & National (FRAO)`** : `FIXs`, `VOR / NDB`, `Airways`, `Zones P / R / D`, `Espaces ATS`, `Autres`.
3. **`3. Aéroports Civils (AD 2)`** : cartes, tableaux `DATA`, pages texte `AD 2` et suppressions `NIL` réunis par code OACI.
4. **`4. Militaire (SO)`** : bases listées dans `aerodromes_militaires.txt`.
5. **`5. Relevées ✓`** : récapitulatif de toutes les modifications cochées en vert, avec aperçu PDF et bouton `↩ Retirer`.
6. **`6. Écartés / Supprimés`** : exclusions automatiques (`Auto`) et suppressions manuelles (`Manuel`), toutes restaurables en 1 clic (`↩ Restaurer`).

---

## 6. Pistes évoquées en réserve pour d’éventuelles suites

Parmi les améliorations identifiées au fil des échanges mais non encore implémentées (à prioriser selon tes futurs besoins réels en production) :
- Navigation **`Page précédente / Page suivante`** dans l’aperçu PDF + **bordure centrale redimensionnable** + cache mémoire des pages rendues.
- **Recherche globale** transversale (pour les recoupements En-Route ↔ Procédures AD 2, ex. repère `KANIG`).
- **Historique multi-cycles** (basculer entre plusieurs AIRAC sauvegardés et nettoyer `.sessions/`).
- **Contrôle de couverture Bulletin ↔ Extraction** (alerte si une page du bulletin n’a pas été rattachée) et ouverture immédiate de l’interface pendant que l’IA tourne en arrière-plan.
- **Éditeur de paramètres dans l’interface** (clé API Gemini, édition directe des listes d’exclusions), **relance IA sur une seule ligne**, ou ajout ultérieur de **colonnes de suivi / commentaires** et d’un **export Excel** si l’outil remplace un jour le tableur manuel.