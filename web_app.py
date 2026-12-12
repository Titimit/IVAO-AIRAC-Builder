import json
from pathlib import Path
import threading
import uuid
import webbrowser

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import uvicorn

from airac_engine import extract_airac_pdf, recompute_summaries, render_page_png, run_ai_enrichment

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"
SESSIONS_DIR = BASE_DIR / ".sessions"
SESSIONS_DIR.mkdir(exist_ok=True)
LAST_SESSION_FILE = SESSIONS_DIR / "last_session.json"

app = FastAPI(title="IVAO France — AIRAC Analyzer")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

STATE_LOCK = threading.Lock()
JOB_STATE = {"running": False, "progress": 0, "message": "Prêt", "error": None}
CURRENT_SESSION: dict | None = None


class ExcludePayload(BaseModel):
    excluded: bool


class CheckPayload(BaseModel):
    checked: bool


def load_last_session():
    global CURRENT_SESSION
    if LAST_SESSION_FILE.exists():
        try:
            data = json.loads(LAST_SESSION_FILE.read_text(encoding="utf-8"))
            if "items" in data and Path(data.get("pdf_path", "")).exists():
                for it in data["items"]:
                    it.setdefault("checked", False)
                recompute_summaries(data)
                CURRENT_SESSION = data
        except Exception:
            CURRENT_SESSION = None


def save_session(session: dict):
    global CURRENT_SESSION
    CURRENT_SESSION = session
    LAST_SESSION_FILE.write_text(json.dumps(session, ensure_ascii=False), encoding="utf-8")


def set_job(running: bool | None = None, progress: int | None = None, message: str | None = None, error: str | None = None):
    with STATE_LOCK:
        if running is not None:
            JOB_STATE["running"] = running
        if progress is not None:
            JOB_STATE["progress"] = progress
        if message is not None:
            JOB_STATE["message"] = message
        JOB_STATE["error"] = error


load_last_session()


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/status")
def get_status():
    with STATE_LOCK:
        return {**JOB_STATE, "has_session": CURRENT_SESSION is not None}


@app.get("/api/session")
def get_session():
    if not CURRENT_SESSION:
        raise HTTPException(status_code=404, detail="Aucune analyse chargée.")
    return {k: v for k, v in CURRENT_SESSION.items() if k != "pdf_path"}


@app.post("/api/analyze")
async def analyze_pdf(file: UploadFile = File(...), use_ai: bool = Form(True)):
    with STATE_LOCK:
        if JOB_STATE["running"]:
            raise HTTPException(status_code=409, detail="Une analyse est déjà en cours.")

    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Merci de déposer un fichier .pdf.")

    session_id = uuid.uuid4().hex[:10]
    safe_name = Path(file.filename).name
    saved_pdf = SESSIONS_DIR / f"{session_id}_{safe_name}"
    saved_pdf.write_bytes(await file.read())

    set_job(running=True, progress=2, message=f"Chargement de {safe_name}...", error=None)

    def worker():
        try:
            session = extract_airac_pdf(
                saved_pdf,
                session_id=session_id,
                on_progress=lambda p, m: set_job(progress=p, message=m),
                project_dir=BASE_DIR,
            )
            save_session(session)
            if use_ai:
                session = run_ai_enrichment(
                    session,
                    project_dir=BASE_DIR,
                    on_progress=lambda p, m: set_job(progress=p, message=m),
                    start_pct=45,
                )
                save_session(session)
            else:
                set_job(progress=100, message="Extraction terminée (mode sans IA).")
            set_job(running=False, progress=100)
        except Exception as err:
            set_job(running=False, progress=0, message="Erreur pendant l'analyse.", error=str(err))

    threading.Thread(target=worker, daemon=True).start()
    return {"ok": True, "session_id": session_id}


@app.post("/api/retry-ai")
def retry_ai():
    with STATE_LOCK:
        if JOB_STATE["running"]:
            raise HTTPException(status_code=409, detail="Un traitement est déjà en cours.")
    if not CURRENT_SESSION:
        raise HTTPException(status_code=404, detail="Aucune session active.")

    set_job(running=True, progress=5, message="Relance de Gemini sur les blocs en attente/échec...", error=None)

    def worker():
        try:
            updated = run_ai_enrichment(
                CURRENT_SESSION,
                project_dir=BASE_DIR,
                on_progress=lambda p, m: set_job(progress=p, message=m),
                start_pct=10,
            )
            save_session(updated)
            set_job(running=False, progress=100)
        except Exception as err:
            set_job(running=False, message="Erreur lors de la relance IA.", error=str(err))

    threading.Thread(target=worker, daemon=True).start()
    return {"ok": True}


@app.post("/api/item/{uid}/check")
def set_item_checked(uid: str, body: CheckPayload):
    if not CURRENT_SESSION:
        raise HTTPException(status_code=404, detail="Aucune session active.")

    with STATE_LOCK:
        target = next((it for it in CURRENT_SESSION["items"] if it["uid"] == uid), None)
        if not target:
            raise HTTPException(status_code=404, detail="Élément introuvable.")

        target["checked"] = body.checked
        recompute_summaries(CURRENT_SESSION)
        save_session(CURRENT_SESSION)
        return {
            "ok": True,
            "item": target,
            "kpis": CURRENT_SESSION["kpis"],
        }


@app.post("/api/item/{uid}/exclude")
def set_item_excluded(uid: str, body: ExcludePayload):
    if not CURRENT_SESSION:
        raise HTTPException(status_code=404, detail="Aucune session active.")

    with STATE_LOCK:
        target = next((it for it in CURRENT_SESSION["items"] if it["uid"] == uid), None)
        if not target:
            raise HTTPException(status_code=404, detail="Élément introuvable.")

        if body.excluded:
            target["excluded"] = True
            target["checked"] = False
            target["exclude_source"] = "manual"
            target["exclude_reason"] = "Supprimé manuellement"
        else:
            target["excluded"] = False
            target["exclude_source"] = None
            target["exclude_reason"] = ""
            if target["scope"] != "military" and not target["summary"] and target["category"] != "Carte" and not target.get("is_pagination"):
                target["ai_status"] = "pending"

        recompute_summaries(CURRENT_SESSION)
        save_session(CURRENT_SESSION)
        return {
            "ok": True,
            "item": target,
            "kpis": CURRENT_SESSION["kpis"],
            "ad_summary": CURRENT_SESSION["ad_summary"],
            "enroute_summary": CURRENT_SESSION["enroute_summary"],
        }


@app.get("/api/page/{session_id}/{page_num}")
def get_page_image(session_id: str, page_num: int, box: str | None = Query(None)):
    if not CURRENT_SESSION or CURRENT_SESSION.get("session_id") != session_id:
        raise HTTPException(status_code=404, detail="Session introuvable.")
    pdf_path = Path(CURRENT_SESSION["pdf_path"])
    if not pdf_path.exists():
        raise HTTPException(status_code=404, detail="Fichier PDF introuvable.")

    highlight = None
    if box:
        try:
            parts = [float(x) for x in box.split(",")]
            if len(parts) == 4:
                highlight = parts
        except ValueError:
            highlight = None

    png = render_page_png(pdf_path, page_num=page_num, highlight_box=highlight)
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "no-store"})


if __name__ == "__main__":
    url = "http://127.0.0.1:8000"
    print(f"\n>>> IVAO AIRAC Analyzer lancé sur : {url}")
    print(">>> Ferme ce terminal (ou Ctrl+C) pour arrêter l'application.\n")
    threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")