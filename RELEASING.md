# Publier une nouvelle version — IVAO AIRAC Builder

Les utilisateurs téléchargent l'application depuis les **Releases GitHub**.
Quand une nouvelle version est publiée, l'application des utilisateurs
affiche une **bannière « Nouvelle version X disponible »** au démarrage
(leur bouton *Télécharger* ouvre la page de la release). Leurs données
(base, analyses, cache IA, réglages) sont conservées automatiquement :
elles vivent dans le dossier de données, **pas** dans l'application —
remplacer l'app ne perd rien.

## Chaîne de release

```
tag vX.Y.Z poussé
      │
      ▼
GitHub Actions (.github/workflows/release.yml)
      ├── macos-latest   → IVAO-AIRAC-Builder.dmg
      └── windows-latest → IVAO-AIRAC-Builder-windows.zip
      │        (smoke test --check sur chaque bundle)
      ▼
Release GitHub vX.Y.Z (assets .dmg + .zip, notes automatiques)
      │
      ▼
Utilisateurs : bannière dans l'app → téléchargent → remplacent l'app
```

## Publier une version (pas à pas)

### 1. Mettre le numéro de version à jour (2 endroits)

- `web_app.py` : `APP_VERSION = "X.Y.Z"`
- `airac_builder.spec` : `CFBundleShortVersionString` et `CFBundleVersion`

Commitez, par exemple sur `Version-1.2.1`.

### 2. Créer le tag et le pousser

```bash
git checkout Version-1.2.1
git pull
git tag vX.Y.Z
git push origin vX.Y.Z
```

### 3. Laisser GitHub Actions travailler (~5-10 minutes)

Onglet **Actions** du dépôt GitHub : le workflow « Release » doit passer
au vert sur les deux jobs (macOS et Windows). En cas d'échec, l'onglet
donne le détail ; corrigez, puis supprimez et recréez le tag.

### 4. Vérifier la Release

Page **Releases** → la release `vX.Y.Z` contient :

- `IVAO-AIRAC-Builder.dmg` (Mac)
- `IVAO-AIRAC-Builder-windows.zip` (Windows)
- Un bloc « Premier lancement » dans la description (copier depuis `GUIDE-INSTALLATION.md`) : les OS bloquent les apps non signées, les utilisateurs doivent savoir quoi cliquer.

Testez le téléchargement sur un autre poste (ou un autre profil) si possible.

## Côté utilisateur (mise à jour)

- **Mac** : ouvrir le `.dmg`, glisser « IVAO AIRAC Builder » vers
  Applications, remplacer l'ancienne version. Au premier lancement de la
  nouvelle version, clic droit → *Ouvrir* si macOS râle (app non signée).
- **Windows** : dézipper, remplacer le dossier de l'application.

Dans les deux cas, **aucune donnée perdue** : base et analyses restent
dans le dossier de données (`~/Library/Application Support/IVAO-AIRAC-Builder/`
sur Mac, `%APPDATA%\IVAO-AIRAC-Builder\` sous Windows — ou le dossier projet
en développement).

## Secours : publier manuellement (sans Actions)

```bash
./build.sh    # Mac/Linux — produit dist/IVAO-AIRAC-Builder.dmg
# Windows : .\build.ps1
gh release create vX.Y.Z dist/IVAO-AIRAC-Builder.dmg dist/IVAO-AIRAC-Builder-windows.zip --generate-notes
```

## Notes

- Les apps ne sont **pas signées** (ni notarisation macOS, ni certificat
  Windows) : c'est assumé (coût/certificats hors périmètre). Le guide
  utilisateur (`GUIDE-INSTALLATION.md`) explique le clic-droit → *Ouvrir*.
- La détection de version interroge `api.github.com/.../releases/latest`
  (dépôt public, sans token), au plus toutes les 6 heures, en
  arrière-plan. Sans réseau, elle échoue silencieusement.
