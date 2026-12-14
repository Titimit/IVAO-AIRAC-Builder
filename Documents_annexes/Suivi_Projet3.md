# Documentation complète du projet — IVAO AIRAC Analyzer (Aurora)

Ce document regroupe l’ensemble du cheminement du projet depuis son origine jusqu’à son état actuel. Il est destiné à permettre à une nouvelle IA, à un développeur ou à un membre d’IVAO France de comprendre le projet comme s’il l’avait construit depuis le début.

---

# 1. Contexte et problématique initiale

## 1.1 Cadre

Le projet s’inscrit dans le réseau virtuel **IVAO**, au sein du département **ATC Opérations** de la division France.

La tâche consiste à maintenir les fichiers secteurs utilisés par le logiciel de contrôle virtuel **Aurora** à partir des informations publiées par le **SIA** dans l’amendement mensuel **AIRAC** de l’AIP France.

## 1.2 Problème

À chaque cycle AIRAC, le SIA publie un PDF contenant les modifications de l’AIP France.

La méthode initiale consistait à :

- parcourir le PDF page par page ;
- repérer les modifications ;
- les retranscrire manuellement dans un fichier Excel ;
- mettre à jour les fichiers Aurora en conséquence.

Selon les cycles, le document peut contenir :

- environ 250 pages ;
- jusqu’à près de 800 pages.

## 1.3 Objectif

L’objectif du projet est de faciliter ce relevé sans le déléguer entièrement à une IA.

Le projet doit :

- filtrer le contenu du PDF ;
- identifier les changements ;
- produire une synthèse lisible ;
- conserver une relecture humaine ;
- éviter les informations inutiles pour Aurora ;
- suivre les changements réellement pris en compte.

---

# 2. Architecture retenue

## 2.1 Choix d’architecture

Plusieurs approches ont été envisagées.

| Approche | Décision | Justification |
|---|---|---|
| Entraîner une IA dédiée | Écartée | Trop coûteuse en données, temps et compétences pour ce besoin |
| Comparer des sources structurées eAIP/AIXM | Non explorée | L’utilisateur souhaitait partir du PDF mensuel SIA |
| Extraction uniquement par règles | Insuffisante seule | Permet de filtrer, mais pas de produire des synthèses lisibles |
| Script de filtrage + LLM + relecture humaine | Retenue | Combine la fiabilité du moteur PDF, la synthèse IA et le contrôle humain |

## 2.2 Progression générale

Le projet s’est développé en trois phases :

1. **Script Excel** : lecture du PDF et génération d’un fichier `.xlsx` ;
2. **Application web locale** : interface interactive avec aperçu PDF ;
3. **Refonte du bulletin et stabilisation** : séparation du bulletin, gestion des pages en regard et amélioration de l’ergonomie.

---

# 3. Phase 1 — Script Excel d’analyse AIRAC

## 3.1 Structure du PDF SIA identifiée

Le PDF AIRAC est structuré de la manière suivante :

1. **Bulletin de mise à jour** ;
2. registre `GEN 0.2` ;
3. checklist `GEN 0.4` ;
4. pages de contenu modifiées.

Le bulletin contient les références des pages :

- à insérer ;
- à supprimer ;
- marquées `NIL`.

Certaines pages de contenu sont :

- des cartes AD 2 ;
- des pages texte ;
- des tableaux DATA ;
- des versos blancs ;
- des pages « en regard » d’anciens cycles.

## 3.2 Marqueurs identifiés

Le SIA signale les changements par :

- une barre verticale noire dans la marge ;
- une flèche :
  - `→` pour un ajout ;
  - `←` pour une suppression ;
- une note `AMDT XX/YY CHG : ...` en bas des cartes.

## 3.3 Extraction initiale

Le moteur basé sur **PyMuPDF** a permis de :

- lire le bulletin ;
- détecter les barres vectorielles ;
- détecter les flèches typographiques ;
- extraire les lignes de tableaux ;
- extraire les pieds de page `CHG` des cartes ;
- produire un fichier Excel structuré.

## 3.4 Format Excel initial

Le fichier Excel contenait initialement trois onglets :

1. `1_Vue_Ensemble` ;
2. `2_Cartes_AD2` ;
3. `3_Textes_GEN_ENR_AD`.

## 3.5 Ajout de Gemini

Google Gemini a été intégré pour résumer les blocs texte et tableaux.

Les choix suivants ont été retenus :

- envoi par lots de blocs ;
- sortie structurée JSON avec Pydantic ;
- cache local dans `cache_ia_airac.json` ;
- relance possible des blocs échoués ;
- exclusion des cartes AD 2 de la synthèse IA car leur note `CHG` est déjà concise.

## 3.6 Gestion des erreurs Gemini

Les problèmes rencontrés ont été :

- modèle `404` indisponible ;
- surcharge temporaire `503` ;
- quota journalier `429`.

Des solutions ont été ajoutées :

- détection des modèles disponibles ;
- bascule automatique vers un autre modèle ;
- réessai après surcharge ;
- arrêt propre si tous les modèles sont indisponibles.

---

# 4. Phase 2 — Passage à la Web App locale

## 4.1 Besoin

L’utilisateur souhaitait passer d’un simple script Excel à une petite application locale permettant :

- l’import d’un PDF ;
- la consultation interactive des changements ;
- l’affichage direct des pages SIA ;
- les filtres ;
- le suivi des relevés ;
- les exclusions réversibles.

## 4.2 Pistes comparées

| Option | Décision | Justification |
|---|---|---|
| Streamlit | Écartée | Trop limitée pour un vrai écran scindé et un PDF zoomable |
| Logiciel bureau classique | Écartée | Moins pratique pour les tableaux et l’aperçu PDF |
| FastAPI + HTML/CSS/JS léger | Retenue | Liberté visuelle complète, local, aucun framework lourd |

## 4.3 Architecture finale

Le projet utilise :

- `web_app.py` : serveur FastAPI ;
- `airac_engine.py` : moteur d’analyse ;
- `static/index.html` : structure ;
- `static/style.css` : présentation ;
- `static/app.js` : interactivité.

L’application s’ouvre en local sur :

```text
http://127.0.0.1:8000