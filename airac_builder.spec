# -*- mode: python ; coding: utf-8 -*-
"""Spec PyInstaller — IVAO AIRAC Builder (mode onedir).

Point d'entrée : app_window.py (serveur local en thread + fenêtre pywebview).
Les données livrées (static/, volumes.json, configs par défaut) sont
embarquées ; au premier lancement, les configs sont amorcées dans le
dossier de données de l'utilisateur (voir _seed_default_configs dans
web_app.py) — jamais écrasées ensuite.

Étape 3 (finitions) : mode fenêtré — pas de console (Mac : bundle .app
« IVAO AIRAC Builder.app » avec icône ; Windows : exe sans console).
Le mode console reste accessible en développement via ``python web_app.py``.
Le smoke test intégré au build (``--check``) passe par l'exécutable du
dossier onedir, qui garde une sortie standard quand on le lance depuis
un terminal.
"""

import sys

from PyInstaller.utils.hooks import collect_submodules

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform.startswith("win")

hiddenimports = collect_submodules("uvicorn") + collect_submodules("multipart") + ["certifi"]

# pywebview charge son backend selon la plateforme au moment du démarrage.
if IS_MAC:
    hiddenimports += ["webview.platforms.cocoa"]
elif IS_WIN:
    hiddenimports += ["webview.platforms.winforms"]
elif sys.platform.startswith("linux"):
    hiddenimports += ["webview.platforms.gtk"]

# Certificats SSL pour les appels HTTPS depuis le bundle : sinon, sur
# macOS packagé, la vérification échoue et la détection de mise à
# jour GitHub ne répond jamais. Voir _ssl_context dans web_app.py.
try:
    import certifi as _certifi

    _CERTIFI_DATAS = [(_certifi.where(), "certifi")]
except Exception:
    _CERTIFI_DATAS = []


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
        *_CERTIFI_DATAS,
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
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="assets/icon.ico" if IS_WIN else None,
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

if IS_MAC:
    app = BUNDLE(
        coll,
        name="IVAO AIRAC Builder.app",
        icon="assets/icon.icns",
        bundle_identifier="com.titimit.ivaoairacbuilder",
        info_plist={
            "CFBundleDisplayName": "IVAO AIRAC Builder",
            "CFBundleName": "IVAO AIRAC Builder",
            "CFBundleShortVersionString": "1.2.4",
            "CFBundleVersion": "1.2.4",
            "NSHighResolutionCapable": True,
            # La webview charge l'API locale en http://127.0.0.1 — autoriser
            # le réseau local en clair (localhost).
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        },
    )
