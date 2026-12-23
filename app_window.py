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


def _status_ok(port: int) -> bool:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/status", timeout=1.0
        ) as response:
            json.loads(response.read())
            return response.status == 200
    except Exception:
        return False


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

    if _status_ok(port):
        print(f"Instance existante détectée sur le port {port}.")
    else:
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
    )
    try:
        webview.start()
    finally:
        if owned:
            _stop_server(server, thread)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
