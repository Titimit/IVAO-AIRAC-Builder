#!/bin/bash
# IVAO AIRAC Builder — installeur double-clic (macOS)
#
# Double-cliquez ce fichier dans le Finder :
#   1. construit l'application si nécessaire (./build.sh),
#   2. installe « IVAO AIRAC Builder.app » dans /Applications
#      (repli : ~/Applications si /Applications n'est pas accessible),
#   3. lève la quarantaine macOS sur l'app installée,
#   4. lance l'application.
set -e
cd "$(dirname "$0")"

APP_SRC="dist/IVAO AIRAC Builder.app"

if [ ! -d "$APP_SRC" ]; then
    echo ">>> Application absente : lancement du build (quelques minutes)…"
    ./build.sh
fi

# Choisir la destination inscriptible.
if [ -w /Applications ]; then
    DEST="/Applications/IVAO AIRAC Builder.app"
else
    mkdir -p "$HOME/Applications"
    DEST="$HOME/Applications/IVAO AIRAC Builder.app"
fi

echo ">>> Installation dans : $DEST"
rm -rf "$DEST"
cp -R "$APP_SRC" "$DEST"

# App construite localement : retirer l'attribut de quarantaine éventuel
# pour éviter l'avertissement Gatekeeper au premier lancement.
xattr -dr com.apple.quarantine "$DEST" 2>/dev/null || true

echo ">>> Lancement…"
open "$DEST"

echo ""
echo "Installé : $DEST"
echo "Vous pourrez ensuite lancer « IVAO AIRAC Builder » depuis le Launchpad."
echo ""
read -n 1 -s -r -p "Appuyez sur une touche pour fermer cette fenêtre…"
