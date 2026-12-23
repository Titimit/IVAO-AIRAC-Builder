# -*- mode: python ; coding: utf-8 -*-
"""Spec PyInstaller — IVAO AIRAC Builder (mode onedir).

Point d'entrée : app_window.py (serveur local en thread + fenêtre pywebview).
Les données livrées (static/, volumes.json, configs par défaut) sont
embarquées ; au premier lancement, les configs sont amorcées dans le
dossier de données de l'utilisateur (voir _seed_default_configs dans
web_app.py) — jamais écrasées ensuite.

Étape 2 : console=True pour pouvoir valider le bundle en ligne de commande
(``--check``). L'étape 3 basculera en mode fenêtré (.app macOS / sans
console Windows) avec l'icône.
"""

import sys

from PyInstaller.utils.hooks import collect_submodules

hiddenimports = collect_submodules("uvicorn") + collect_submodules("multipart")

# pywebview charge son backend selon la plateforme au moment du démarrage.
if sys.platform == "darwin":
    hiddenimports += ["webview.platforms.cocoa"]
elif sys.platform.startswith("win"):
    hiddenimports += ["webview.platforms.winforms"]
elif sys.platform.startswith("linux"):
    hiddenimports += ["webview.platforms.gtk"]


a = Analysis(
    ["app_window.py"],
    pathex=[],
    binaries=[],
    datas=[
        ("static", "static"),
        ("volumes.json", "."),
        ("aerodromes_militaires.txt", "."),
        ("chapitres_exclus.txt", "."),
        ("donnees_exclues.txt", "."),
    ],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="IVAO-AIRAC-Builder",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="IVAO-AIRAC-Builder",
)
