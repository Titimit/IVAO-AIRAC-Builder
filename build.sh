#!/usr/bin/env bash
# Build du bundle autonome (macOS d'abord, Linux compatible).
# Produit : dist/IVAO-AIRAC-Builder/  (dossier onedir)
# Usage   : ./build.sh
set -euo pipefail
cd "$(dirname "$0")"

PYVER=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
case "$PYVER" in
    3.9|3.1[0-9]|3.[2-9][0-9]) ;;
    *) echo "Python >= 3.9 requis (trouvé : $PYVER). Installez Python depuis https://www.python.org/downloads/ puis relancez."; exit 1 ;;
esac
echo ">>> Python $PYVER"

VENV=.venv-build
if [ ! -x "$VENV/bin/python" ]; then
    echo ">>> Création de l'environnement de build ($VENV)…"
    python3 -m venv "$VENV"
fi

echo ">>> Installation des dépendances (runtime + build)…"
"$VENV/bin/pip" install --quiet --upgrade pip
"$VENV/bin/pip" install --quiet -r requirements.txt -r requirements-build.txt

echo ">>> PyInstaller…"
"$VENV/bin/pyinstaller" --noconfirm airac_builder.spec

EXE="dist/IVAO-AIRAC-Builder/IVAO-AIRAC-Builder"
echo ">>> Smoke test du bundle (--check)…"
IVAO_DATA_DIR="$(mktemp -d)" "$EXE" --check --port 8765

if [ "$(uname)" = "Darwin" ] && [ -d "dist/IVAO AIRAC Builder.app" ]; then
    echo ">>> Création du .dmg d'installation…"
    rm -rf dist/dmg-staging
    mkdir -p dist/dmg-staging
    cp -R "dist/IVAO AIRAC Builder.app" dist/dmg-staging/
    ln -s /Applications dist/dmg-staging/Applications
    cp GUIDE-INSTALLATION.md dist/dmg-staging/
    hdiutil create -volname "IVAO AIRAC Builder" -srcfolder dist/dmg-staging -ov -format UDZO "dist/IVAO-AIRAC-Builder.dmg" >/dev/null
    rm -rf dist/dmg-staging
fi

echo ""
echo "Bundle prêt : dist/IVAO-AIRAC-Builder/"
if [ "$(uname)" = "Darwin" ]; then
    echo "Application : dist/IVAO AIRAC Builder.app"
    echo "Installeur .dmg : dist/IVAO-AIRAC-Builder.dmg (glisser-déposer vers Applications)"
    echo "Ou double-cliquez installer.command pour installer dans /Applications."
else
    echo "Lancement : dist/IVAO-AIRAC-Builder/IVAO-AIRAC-Builder"
fi
