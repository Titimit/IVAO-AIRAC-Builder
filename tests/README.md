# Tests du projet

Toutes les suites sont versionnées ici (auparavant elles vivaient hors du dépôt).

## Python

Prérequis : environnement du projet (`.venv`), dépendances de `requirements.txt`.
Certaines suites utilisent les PDF `airac.pdf` / `airac2.pdf` présents à la racine
du projet (fichiers volumineux, non versionnés).

```bash
.venv/bin/python tests/test_volumes.py        # registre des volumes eAIP
.venv/bin/python tests/test_base_engine.py    # moteur base de référence
.venv/bin/python tests/test_base_api.py       # API base (import, merge, comparaison)
.venv/bin/python tests/test_tags.py           # système de tags
.venv/bin/python tests/test_cache_regress.py  # cache IA / régénération
.venv/bin/python tests/test_regen.py          # régénération de synthèses
.venv/bin/python tests/test_page_refs.py      # pages GEN 0.2/0.4, appariement cartes nouvelles
.venv/bin/python tests/test_unnamed_suppression.py # suppressions anonymes : ni IA ni cache
.venv/bin/python tests/test_aurora_api.py     # vérification Aurora (import zip, analyse)
.venv/bin/python tests/test_packaging.py      # dossier de données, port libre, app_window --check
.venv/bin/python tests/test_shortcuts_api.py  # raccourcis clavier (réglages Paramètres)
```

## JavaScript (JSDOM)

Prérequis : Node.js, et le serveur de développement en cours d'exécution sur
`http://127.0.0.1:8000` avec une analyse ouverte (les suites ouvrent la première
analyse sauvegardée si besoin).

```bash
cd tests/js
npm install   # première fois (jsdom)
node aurora_ui.mjs      # zone Aurora des Relevées (surimpression, traitées, repli)
node compare_guard.mjs  # garde anti-double-clic de la comparaison ⇄
node smoke5.mjs         # smoke complet de l'interface (session réelle)
node splash.mjs         # écran de lancement (clic pour passer, disparition auto)
node global_search_focus.mjs # barre de recherche globale : blur après résultat, clic pour rouvrir
node shortcuts.mjs          # raccourcis clavier : défauts, capture, conflit, garde-fous
node selection.mjs          # sélection de texte : clic de fin de sélection, raccourcis neutralisés
```

> **Ordre d'exécution** : `smoke5.mjs` suppose que l'analyse du cycle **13/2026**
> (`airac.pdf`) est l'analyse active. `aurora_ui.mjs` ouvre, lui, la première
> analyse trouvée dans `.sessions/analyses/` — s'il s'agit de `airac2.pdf`
> (12/2026), `smoke5.mjs` échoue sur le badge de merge. Réouvrir `airac.pdf`
> avant de relancer `smoke5.mjs` :
>
> ```bash
> curl -X POST http://127.0.0.1:8000/api/analyses/<id_airac.pdf>/open
> ```
