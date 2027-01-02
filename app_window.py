"""Point d'entrée fenêtré de l'IVAO AIRAC Builder.

Démarre le serveur local (si aucun n'écoute déjà sur le port choisi),
ouvre l'interface dans une fenêtre native pywebview, et arrête le
serveur à la fermeture de la fenêtre — uniquement si ce processus l'a
démarré. Le lancement navigateur classique reste possible via
``python web_app.py``.

Mode ``--check`` : démarre le serveur, vérifie /api/status, arrête,
code de retour 0/1 — pour les tests et la validation des bundles
(l'import de pywebview est paresseux, inutile dans ce mode).
"""

import argparse
import json
import sys
import threading
import time
import urllib.request

import uvicorn

import web_app


def _fetch_status(port: int):
    """Statut JSON du serveur sur `port`, ou None si rien ne répond."""
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/status", timeout=1.0
        ) as response:
            if response.status != 200:
                return None
            return json.loads(response.read())
    except Exception:
        return None


def _status_ok(port: int) -> bool:
    return _fetch_status(port) is not None


def _is_reusable_instance(info) -> bool:
    """True si le serveur joignable est une instance de la même famille.

    L'app packagée (téléchargée) ne doit jamais ouvrir sa fenêtre sur le
    serveur de développement lancé depuis le dépôt (python web_app.py) :
    ni la même version, ni le même dossier de données. Symétriquement,
    l'app dev n'écrase pas une app packagée déjà ouverte.
    """
    if not info:
        return False
    return (
        bool(info.get("packaged", False))
        == bool(getattr(sys, "frozen", False))
        and info.get("version") == web_app.APP_VERSION
    )


def _wait_ready(port: int, attempts: int = 60) -> bool:
    for _ in range(attempts):
        if _status_ok(port):
            return True
        time.sleep(0.25)
    return False


def _start_server(port: int):
    server = uvicorn.Server(
        uvicorn.Config(
            web_app.app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return server, thread


def _stop_server(server, thread) -> None:
    server.should_exit = True
    thread.join(timeout=5)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="IVAO AIRAC Builder (fenêtre)"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="démarre le serveur, vérifie /api/status, arrête",
    )
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    port = args.port
    owned = False
    server = None
    thread = None

    existing = _fetch_status(port)
    if _is_reusable_instance(existing):
        print(f"Instance existante détectée sur le port {port}.")
    else:
        if existing:
            print(
                f"Instance différente sur le port {port} "
                f"(version {existing.get('version')}, "
                f"packagée : {existing.get('packaged')}, "
                f"données : {existing.get('data_dir')}) — "
                "démarrage d'une instance séparée."
            )
        port = web_app.find_free_port(port)
        server, thread = _start_server(port)
        owned = True
        if not _wait_ready(port):
            print(
                "Le serveur local n'a pas démarré à temps.",
                file=sys.stderr,
            )
            _stop_server(server, thread)
            return 1

    url = f"http://127.0.0.1:{port}"

    if args.check:
        print(f"OK {url} (serveur démarré par ce processus : {owned})")
        if owned:
            _stop_server(server, thread)
        return 0

    import webview

    webview.create_window(
        "IVAO AIRAC Builder",
        url=url,
        width=1400,
        height=900,
        min_size=(1024, 640),
        # pywebview injecte « user-select: none » sur tout le document quand
        # text_select=False (défaut) : sans cette option, impossible de
        # sélectionner ni de copier un texte dans l'app packagée, alors que
        # la même page ouverte dans un navigateur reste sélectionnable.
        text_select=True,
    )
    try:
        webview.start()
    finally:
        if owned:
            _stop_server(server, thread)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
