import asyncio
import json
import os
import re
import shutil
import threading
import traceback
import uuid
import webbrowser

from datetime import datetime, timezone
from pathlib import Path

from fastapi import (
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
)
from fastapi.responses import (
    FileResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import uvicorn

import airac_engine

from airac_engine import (
    extract_airac_pdf,
    get_auto_exclude_reason,
    load_excluded_chapters,
    recompute_summaries,
    render_page_png,
    run_ai_enrichment,
)


# =============================================================================
# CHEMINS DU PROJET
# =============================================================================

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

SESSIONS_DIR = BASE_DIR / ".sessions"
ANALYSES_DIR = SESSIONS_DIR / "analyses"

LEGACY_SESSION_FILE = (
    SESSIONS_DIR / "last_session.json"
)

SESSIONS_DIR.mkdir(
    parents=True,
    exist_ok=True,
)

ANALYSES_DIR.mkdir(
    parents=True,
    exist_ok=True,
)


# =============================================================================
# APPLICATION ET ÉTAT DU SERVEUR
# =============================================================================

app = FastAPI(
    title="IVAO France — AIRAC Analyzer"
)

app.mount(
    "/static",
    StaticFiles(directory=STATIC_DIR),
    name="static",
)

STATE_LOCK = threading.RLock()

JOB_STATE = {
    "running": False,
    "progress": 0,
    "message": "Prêt",
    "error": None,
    "analysis_id": None,
}

# Aucune session n'est automatiquement ouverte au démarrage.
CURRENT_SESSION: dict | None = None
CURRENT_ANALYSIS_ID: str | None = None
UVICORN_SERVER: uvicorn.Server | None = None


# =============================================================================
# MODÈLES DES REQUÊTES
# =============================================================================

class ExcludePayload(BaseModel):
    excluded: bool


class CheckPayload(BaseModel):
    checked: bool


# =============================================================================
# UTILITAIRES
# =============================================================================

def utc_now() -> str:
    return datetime.now(
        timezone.utc
    ).isoformat(timespec="seconds")


def validate_analysis_id(
    analysis_id: str,
) -> str:
    """Valide l'identifiant pour empêcher une traversée de dossiers."""
    if not re.fullmatch(
        r"[A-Za-z0-9_-]{1,64}",
        analysis_id or "",
    ):
        raise HTTPException(
            status_code=400,
            detail="Identifiant d'analyse invalide.",
        )

    return analysis_id


def get_analysis_paths(
    analysis_id: str,
) -> dict[str, Path]:
    analysis_id = validate_analysis_id(
        analysis_id
    )

    directory = (
        ANALYSES_DIR / analysis_id
    )

    if (
        directory.resolve().parent
        != ANALYSES_DIR.resolve()
    ):
        raise HTTPException(
            status_code=400,
            detail="Chemin d'analyse invalide.",
        )

    return {
        "directory": directory,
        "pdf": directory / "source.pdf",
        "session": directory / "session.json",
        "manifest": directory / "manifest.json",
    }


def atomic_write_json(
    path: Path,
    data: dict,
) -> None:
    """Écrit un JSON temporaire puis remplace le fichier cible."""
    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    temporary_path = path.with_name(
        path.name + ".tmp"
    )

    temporary_path.write_text(
        json.dumps(
            data,
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    os.replace(
        temporary_path,
        path,
    )


def read_json_file(
    path: Path,
) -> dict:
    try:
        return json.loads(
            path.read_text(
                encoding="utf-8"
            )
        )
    except FileNotFoundError:
        raise
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=(
                f"Impossible de lire "
                f"{path.name} : {error}"
            ),
        )


def calculate_default_exclusion_reason(
    item: dict,
) -> str:
    """Calcule la raison d'exclusion automatique initiale."""

    if (
        item.get("nature")
        == "Page en regard / cycle précédent"
    ):
        return (
            "Page en regard (cycle précédent)"
        )

    # Règles facultatives liées aux données techniques,
    # si elles existent dans la version du moteur installée.
    data_rules_loader = getattr(
        airac_engine,
        "load_excluded_data_rules",
        None,
    )

    data_reason_function = getattr(
        airac_engine,
        "get_excluded_data_reason",
        None,
    )

    if (
        callable(data_rules_loader)
        and callable(data_reason_function)
    ):
        try:
            data_rules = data_rules_loader(
                BASE_DIR
            )

            data_reason = data_reason_function(
                item,
                data_rules,
            )

            if data_reason:
                return data_reason

        except Exception as error:
            print(
                "Avertissement : impossible "
                "d'évaluer les règles de "
                f"données exclues : {error}"
            )

    try:
        chapter_rules = load_excluded_chapters(
            BASE_DIR
        )

        reason = get_auto_exclude_reason(
            ref=item.get(
                "ref_aip",
                "",
            ),
            scope=item.get(
                "scope",
                "enroute",
            ),
            ad_name=item.get(
                "ad_name",
                "",
            ),
            note_chg=(
                item.get("summary", "")
                if item.get("category")
                == "Carte"
                else ""
            ),
            text_sample=item.get(
                "extrait_brut",
                "",
            ),
            is_pagination=item.get(
                "is_pagination",
                False,
            ),
            excluded_chapters=chapter_rules,
        )

        return reason or ""

    except Exception as error:
        print(
            "Avertissement : impossible "
            "de recalculer les exclusions "
            f"automatiques : {error}"
        )

        return ""


def ensure_session_schema(
    session: dict,
) -> dict:
    """
    Complète les anciennes sessions avec les champs nécessaires.
    Préserve les coches et exclusions déjà sauvegardées.
    """
    session.setdefault("items", [])
    session.setdefault("bulletin_events", [])
    session.setdefault("bulletin_pages", [])
    session.setdefault("meta", {})
    session.setdefault("total_pages", 0)

    for item in session["items"]:
        item.setdefault("checked", False)
        item.setdefault("excluded", False)
        item.setdefault("exclude_source", None)
        item.setdefault("exclude_reason", "")
        item.setdefault("scope", "enroute")
        item.setdefault("category", "Autres")
        item.setdefault("importance", "À vérifier")
        item.setdefault("action", "")
        item.setdefault("oaci", "")
        item.setdefault("ai_status", "skipped")
        item.setdefault("is_pagination", False)

        item.setdefault(
            "auto_exclusion_overridden",
            False,
        )

        item.setdefault(
            "manual_excluded",
            item.get("exclude_source") == "manual",
        )

        item.setdefault(
            "manual_previous_state",
            None,
        )

        if "default_exclude_reason" not in item:
            if (
                item.get("exclude_source") == "auto"
                and item.get("exclude_reason")
            ):
                item["default_exclude_reason"] = (
                    item["exclude_reason"]
                )
            else:
                item["default_exclude_reason"] = (
                    calculate_default_exclusion_reason(
                        item
                    )
                )

    recompute_summaries(session)

    return session


def manifest_for_session(
    session: dict,
    existing_manifest: dict | None = None,
    status: str = "ready",
) -> dict:
    existing_manifest = (
        existing_manifest or {}
    )

    metadata = session.get("meta", {})
    kpis = session.get("kpis", {})
    now = utc_now()

    return {
        "analysis_id": (
            session.get("analysis_id")
            or session.get("session_id")
        ),
        "filename": session.get(
            "filename",
            "document.pdf",
        ),
        "full_cycle": metadata.get(
            "full_cycle",
            "INCONNU",
        ),
        "eff_date": metadata.get(
            "eff_date",
            "",
        ),
        "total_pages": session.get(
            "total_pages",
            0,
        ),
        "item_count": len(
            session.get("items", [])
        ),
        "checked_count": kpis.get(
            "checked_total",
            0,
        ),
        "created_at": (
            session.get("created_at")
            or existing_manifest.get("created_at")
            or now
        ),
        "updated_at": now,
        "last_opened_at": (
            session.get("last_opened_at")
            or existing_manifest.get("last_opened_at")
            or now
        ),
        "status": status,
    }


def save_analysis_session(
    session: dict,
    make_current: bool = True,
    status: str = "ready",
) -> None:
    """Sauvegarde la session et son manifeste."""
    global CURRENT_SESSION
    global CURRENT_ANALYSIS_ID

    ensure_session_schema(session)

    analysis_id = validate_analysis_id(
        session.get("analysis_id")
        or session.get("session_id")
        or ""
    )

    session["analysis_id"] = analysis_id
    session["session_id"] = analysis_id

    paths = get_analysis_paths(
        analysis_id
    )

    paths["directory"].mkdir(
        parents=True,
        exist_ok=True,
    )

    if paths["pdf"].exists():
        session["pdf_path"] = str(
            paths["pdf"]
        )

    existing_manifest = {}

    if paths["manifest"].exists():
        try:
            existing_manifest = json.loads(
                paths["manifest"].read_text(
                    encoding="utf-8"
                )
            )
        except Exception:
            existing_manifest = {}

    session["updated_at"] = utc_now()

    if not session.get("created_at"):
        session["created_at"] = (
            existing_manifest.get("created_at")
            or session["updated_at"]
        )

    if not session.get("last_opened_at"):
        session["last_opened_at"] = (
            existing_manifest.get("last_opened_at")
            or session["updated_at"]
        )

    atomic_write_json(
        paths["session"],
        session,
    )

    atomic_write_json(
        paths["manifest"],
        manifest_for_session(
            session,
            existing_manifest=existing_manifest,
            status=status,
        ),
    )

    if make_current:
        with STATE_LOCK:
            CURRENT_SESSION = session
            CURRENT_ANALYSIS_ID = analysis_id


def set_job(
    running: bool | None = None,
    progress: int | None = None,
    message: str | None = None,
    error: str | None = None,
    analysis_id: str | None = None,
) -> None:
    with STATE_LOCK:
        if running is not None:
            JOB_STATE["running"] = running

        if progress is not None:
            JOB_STATE["progress"] = progress

        if message is not None:
            JOB_STATE["message"] = message

        JOB_STATE["error"] = error

        if analysis_id is not None:
            JOB_STATE["analysis_id"] = analysis_id


def reserve_job(
    analysis_id: str,
    message: str,
) -> None:
    with STATE_LOCK:
        if JOB_STATE["running"]:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Un autre traitement "
                    "est déjà en cours."
                ),
            )

        JOB_STATE.update(
            {
                "running": True,
                "progress": 1,
                "message": message,
                "error": None,
                "analysis_id": analysis_id,
            }
        )


def load_analysis_from_disk(
    analysis_id: str,
) -> dict:
    paths = get_analysis_paths(
        analysis_id
    )

    if not paths["session"].exists():
        raise HTTPException(
            status_code=404,
            detail="Analyse sauvegardée introuvable.",
        )

    session = read_json_file(
        paths["session"]
    )

    session["analysis_id"] = analysis_id
    session["session_id"] = analysis_id

    if paths["pdf"].exists():
        session["pdf_path"] = str(
            paths["pdf"]
        )
    else:
        old_pdf = Path(
            session.get("pdf_path", "")
        )

        if not old_pdf.exists():
            raise HTTPException(
                status_code=404,
                detail=(
                    "PDF source introuvable "
                    "pour cette analyse."
                ),
            )

        session["pdf_path"] = str(old_pdf)

    return ensure_session_schema(session)


# =============================================================================
# CATALOGUE DES ANALYSES
# =============================================================================

def list_saved_analyses() -> list[dict]:
    analyses = []

    for directory in ANALYSES_DIR.iterdir():
        if not directory.is_dir():
            continue

        manifest_path = directory / "manifest.json"
        session_path = directory / "session.json"
        source_pdf = directory / "source.pdf"

        if manifest_path.exists():
            try:
                manifest = json.loads(
                    manifest_path.read_text(
                        encoding="utf-8"
                    )
                )
            except Exception as error:
                print(
                    f"Manifeste illisible "
                    f"{manifest_path}: {error}"
                )
                continue

        elif session_path.exists():
            try:
                session = json.loads(
                    session_path.read_text(
                        encoding="utf-8"
                    )
                )

                ensure_session_schema(session)

                manifest = manifest_for_session(
                    session,
                    status="ready",
                )

                atomic_write_json(
                    manifest_path,
                    manifest,
                )

            except Exception as error:
                print(
                    "Impossible de reconstruire "
                    f"le manifeste de "
                    f"{directory.name}: {error}"
                )
                continue

        else:
            continue

        analysis_id = manifest.get(
            "analysis_id",
            directory.name,
        )

        if not re.fullmatch(
            r"[A-Za-z0-9_-]{1,64}",
            analysis_id,
        ):
            continue

        pdf_exists = source_pdf.exists()

        if not pdf_exists:
            old_pdf_path = Path(
                manifest.get("pdf_path", "")
            )

            pdf_exists = old_pdf_path.exists()

        analyses.append(
            {
                "analysis_id": analysis_id,
                "filename": manifest.get(
                    "filename",
                    "document.pdf",
                ),
                "full_cycle": manifest.get(
                    "full_cycle",
                    "INCONNU",
                ),
                "created_at": manifest.get(
                    "created_at",
                    "",
                ),
                "updated_at": manifest.get(
                    "updated_at",
                    "",
                ),
                "last_opened_at": manifest.get(
                    "last_opened_at",
                    "",
                ),
                "status": manifest.get(
                    "status",
                    "ready",
                ),
                "pdf_exists": pdf_exists,
            }
        )

    analyses.sort(
        key=lambda analysis: (
            analysis.get("last_opened_at")
            or analysis.get("updated_at")
            or analysis.get("created_at")
            or ""
        ),
        reverse=True,
    )

    return analyses


# =============================================================================
# MIGRATION DE L'ANCIENNE SESSION
# =============================================================================

def migrate_legacy_session() -> None:
    """
    Migre l'ancienne last_session.json sans supprimer l'original.
    """
    if not LEGACY_SESSION_FILE.exists():
        return

    try:
        legacy_session = json.loads(
            LEGACY_SESSION_FILE.read_text(
                encoding="utf-8"
            )
        )
    except Exception as error:
        print(
            "Impossible de lire l'ancienne session :",
            error,
        )
        return

    if (
        not isinstance(legacy_session, dict)
        or not legacy_session.get("items")
    ):
        return

    old_pdf_path = Path(
        legacy_session.get("pdf_path", "")
    )

    if not old_pdf_path.exists():
        print(
            "Ancienne session trouvée, "
            "mais son PDF source est absent. "
            "Migration ignorée."
        )
        return

    analysis_id = (
        legacy_session.get("analysis_id")
        or legacy_session.get("session_id")
        or uuid.uuid4().hex
    )

    if not re.fullmatch(
        r"[A-Za-z0-9_-]{1,64}",
        analysis_id,
    ):
        analysis_id = uuid.uuid4().hex

    paths = get_analysis_paths(
        analysis_id
    )

    if paths["session"].exists():
        return

    paths["directory"].mkdir(
        parents=True,
        exist_ok=True,
    )

    try:
        shutil.copy2(
            old_pdf_path,
            paths["pdf"],
        )
    except Exception as error:
        print(
            "Impossible de copier l'ancien PDF :",
            error,
        )
        return

    legacy_session["analysis_id"] = analysis_id
    legacy_session["session_id"] = analysis_id
    legacy_session["pdf_path"] = str(paths["pdf"])

    legacy_session.setdefault(
        "filename",
        old_pdf_path.name,
    )

    legacy_session.setdefault(
        "created_at",
        utc_now(),
    )

    legacy_session.setdefault(
        "last_opened_at",
        utc_now(),
    )

    save_analysis_session(
        legacy_session,
        make_current=False,
        status="ready",
    )

    print(
        f"Ancienne session migrée : {analysis_id}"
    )


def recover_interrupted_analyses() -> None:
    """
    Marque les analyses laissées à l'état processing lors d'un arrêt
    ou d'un plantage du serveur.
    """
    for directory in ANALYSES_DIR.iterdir():
        if not directory.is_dir():
            continue

        manifest_path = directory / "manifest.json"

        if not manifest_path.exists():
            continue

        try:
            manifest = json.loads(
                manifest_path.read_text(
                    encoding="utf-8"
                )
            )
        except Exception:
            continue

        if manifest.get("status") != "processing":
            continue

        manifest["status"] = "error"
        manifest["error"] = (
            "Le serveur s'est arrêté avant "
            "la fin du traitement."
        )
        manifest["updated_at"] = utc_now()

        atomic_write_json(
            manifest_path,
            manifest,
        )


# Migre l'ancienne session et laisse le menu d'accueil décider
# quelle analyse sera ouverte.
migrate_legacy_session()
recover_interrupted_analyses()


# =============================================================================
# APPLICATION ET ÉTAT GLOBAL
# =============================================================================

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

# Les constantes de chemins doivent être prêtes avant le lancement
# des routes FastAPI.
SESSIONS_DIR = BASE_DIR / ".sessions"
ANALYSES_DIR = SESSIONS_DIR / "analyses"
LEGACY_SESSION_FILE = SESSIONS_DIR / "last_session.json"

SESSIONS_DIR.mkdir(
    parents=True,
    exist_ok=True,
)

ANALYSES_DIR.mkdir(
    parents=True,
    exist_ok=True,
)

app = FastAPI(
    title="IVAO France — AIRAC Analyzer"
)

app.mount(
    "/static",
    StaticFiles(directory=STATIC_DIR),
    name="static",
)

STATE_LOCK = threading.RLock()

JOB_STATE = {
    "running": False,
    "progress": 0,
    "message": "Prêt",
    "error": None,
    "analysis_id": None,
}

CURRENT_SESSION: dict | None = None
CURRENT_ANALYSIS_ID: str | None = None
UVICORN_SERVER: uvicorn.Server | None = None


# =============================================================================
# MODÈLES API
# =============================================================================

class ExcludePayload(BaseModel):
    excluded: bool


class CheckPayload(BaseModel):
    checked: bool


# =============================================================================
# ROUTES PRINCIPALES
# =============================================================================

@app.get("/")
def index():
    return FileResponse(
        STATIC_DIR / "index.html"
    )


@app.get("/api/status")
def get_status():
    with STATE_LOCK:
        return {
            **JOB_STATE,
            "has_session": (
                CURRENT_SESSION is not None
            ),
            "current_analysis_id": (
                CURRENT_ANALYSIS_ID
            ),
        }


@app.get("/api/session")
def get_session():
    with STATE_LOCK:
        if CURRENT_SESSION is None:
            raise HTTPException(
                status_code=404,
                detail="Aucune analyse ouverte.",
            )

        payload = json.loads(
            json.dumps(
                CURRENT_SESSION,
                ensure_ascii=False,
            )
        )

    # Ne pas transmettre le chemin absolu du PDF au navigateur.
    payload.pop("pdf_path", None)

    return payload


@app.post("/api/session/close")
def close_current_session():
    global CURRENT_SESSION
    global CURRENT_ANALYSIS_ID

    with STATE_LOCK:
        if JOB_STATE["running"]:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Impossible de fermer une analyse "
                    "pendant un traitement."
                ),
            )

        CURRENT_SESSION = None
        CURRENT_ANALYSIS_ID = None

    return {"ok": True}


# =============================================================================
# CATALOGUE DES ANALYSES
# =============================================================================

@app.get("/api/analyses")
def get_analyses():
    return {
        "analyses": list_saved_analyses()
    }


@app.post(
    "/api/analyses/{analysis_id}/open"
)
def open_analysis(
    analysis_id: str,
):
    analysis_id = validate_analysis_id(
        analysis_id
    )

    with STATE_LOCK:
        if JOB_STATE["running"]:
            raise HTTPException(
                status_code=409,
                detail="Un traitement est déjà en cours.",
            )

    session = load_analysis_from_disk(
        analysis_id
    )

    session["last_opened_at"] = utc_now()

    save_analysis_session(
        session,
        make_current=True,
        status="ready",
    )

    return {
        "ok": True,
        "analysis_id": analysis_id,
    }


@app.delete(
    "/api/analyses/{analysis_id}"
)
def delete_analysis(
    analysis_id: str,
):
    global CURRENT_SESSION
    global CURRENT_ANALYSIS_ID

    analysis_id = validate_analysis_id(
        analysis_id
    )

    with STATE_LOCK:
        if (
            JOB_STATE["running"]
            and JOB_STATE.get("analysis_id")
            == analysis_id
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    "Cette analyse est en cours "
                    "et ne peut pas être supprimée."
                ),
            )

    paths = get_analysis_paths(
        analysis_id
    )

    if not paths["directory"].exists():
        raise HTTPException(
            status_code=404,
            detail="Analyse introuvable.",
        )

    shutil.rmtree(
        paths["directory"]
    )

    with STATE_LOCK:
        if CURRENT_ANALYSIS_ID == analysis_id:
            CURRENT_SESSION = None
            CURRENT_ANALYSIS_ID = None

    return {
        "ok": True,
        "analysis_id": analysis_id,
    }


# =============================================================================
# TRAITEMENT D'UNE ANALYSE ET SAUVEGARDE
# =============================================================================

def build_config_snapshot() -> dict:
    """
    Conserve dans chaque analyse un instantané des réglages appliqués.
    """
    military_loader = getattr(
        airac_engine,
        "load_military_oaci",
        None,
    )

    military_codes = (
        sorted(military_loader(BASE_DIR))
        if callable(military_loader)
        else []
    )

    excluded_chapters = [
        {
            "prefix": prefix,
            "reason": reason,
        }
        for prefix, reason
        in load_excluded_chapters(BASE_DIR)
    ]

    return {
        "military_oaci": military_codes,
        "excluded_chapters": excluded_chapters,
    }


def run_pdf_analysis_worker(
    analysis_id: str,
    paths: dict[str, Path],
    filename: str,
    created_at: str,
    use_ai: bool,
    existing_manifest: dict | None = None,
) -> None:
    """
    Extrait le PDF, sauvegarde la nouvelle session puis, si demandé,
    lance la synthèse Gemini.
    """
    existing_manifest = (
        existing_manifest or {}
    )

    try:
        session = extract_airac_pdf(
            paths["pdf"],
            session_id=analysis_id,
            on_progress=lambda percentage, message:
                set_job(
                    progress=percentage,
                    message=message,
                    analysis_id=analysis_id,
                ),
            project_dir=BASE_DIR,
        )

        session["analysis_id"] = analysis_id
        session["session_id"] = analysis_id
        session["filename"] = filename
        session["pdf_path"] = str(paths["pdf"])

        session["created_at"] = (
            existing_manifest.get(
                "created_at",
                created_at,
            )
        )

        session["last_opened_at"] = utc_now()
        session["config_snapshot"] = (
            build_config_snapshot()
        )

        ensure_session_schema(session)

        save_analysis_session(
            session,
            make_current=True,
            status=(
                "processing"
                if use_ai
                else "ready"
            ),
        )

        if use_ai:
            run_ai_enrichment(
                session,
                project_dir=BASE_DIR,
                on_progress=lambda percentage, message:
                    set_job(
                        progress=percentage,
                        message=message,
                        analysis_id=analysis_id,
                    ),
                start_pct=45,
            )

            save_analysis_session(
                session,
                make_current=True,
                status="ready",
            )

        final_message = (
            "Analyse terminée."
            if use_ai
            else "Extraction terminée (mode sans IA)."
        )

        set_job(
            running=False,
            progress=100,
            message=final_message,
            error=None,
            analysis_id=analysis_id,
        )

    except Exception as error:
        traceback.print_exc()

        # Si une ancienne session complète existe, on la conserve
        # et on garde le catalogue utilisable pour une nouvelle tentative.
        old_session_exists = (
            paths["session"].exists()
        )

        try:
            manifest = (
                read_json_file(paths["manifest"])
                if paths["manifest"].exists()
                else {}
            )

            manifest.update(
                {
                    "analysis_id": analysis_id,
                    "filename": filename,
                    "status": (
                        "ready"
                        if old_session_exists
                        else "error"
                    ),
                    "error": str(error),
                    "updated_at": utc_now(),
                }
            )

            atomic_write_json(
                paths["manifest"],
                manifest,
            )

        except Exception:
            traceback.print_exc()

        set_job(
            running=False,
            progress=0,
            message="Erreur pendant l'analyse.",
            error=str(error),
            analysis_id=analysis_id,
        )


# =============================================================================
# NOUVELLE ANALYSE
# =============================================================================

@app.post("/api/analyze")
async def analyze_pdf(
    file: UploadFile = File(...),
    use_ai: bool = Form(True),
):
    global CURRENT_SESSION
    global CURRENT_ANALYSIS_ID

    raw_filename = file.filename or ""

    if not raw_filename.lower().endswith(".pdf"):
        await file.close()

        raise HTTPException(
            status_code=400,
            detail="Merci de déposer un fichier PDF.",
        )

    filename = (
        raw_filename
        .replace("\\", "/")
        .split("/")[-1]
    )

    try:
        contents = await file.read()
    finally:
        await file.close()

    if not contents:
        raise HTTPException(
            status_code=400,
            detail="Le fichier PDF est vide.",
        )

    if not contents.startswith(b"%PDF"):
        raise HTTPException(
            status_code=400,
            detail=(
                "Le fichier sélectionné ne semble "
                "pas être un PDF valide."
            ),
        )

    analysis_id = uuid.uuid4().hex

    # Réserve le traitement avant de créer des fichiers.
    reserve_job(
        analysis_id,
        f"Chargement de {filename}...",
    )

    with STATE_LOCK:
        CURRENT_SESSION = None
        CURRENT_ANALYSIS_ID = None

    paths = get_analysis_paths(
        analysis_id
    )

    created_at = utc_now()

    try:
        paths["directory"].mkdir(
            parents=True,
            exist_ok=True,
        )

        paths["pdf"].write_bytes(
            contents
        )

        atomic_write_json(
            paths["manifest"],
            {
                "analysis_id": analysis_id,
                "filename": filename,
                "full_cycle": "Analyse en cours",
                "eff_date": "",
                "created_at": created_at,
                "updated_at": created_at,
                "last_opened_at": created_at,
                "status": "processing",
            },
        )

    except Exception as error:
        shutil.rmtree(
            paths["directory"],
            ignore_errors=True,
        )

        set_job(
            running=False,
            progress=0,
            message="Impossible d'enregistrer le PDF.",
            error=str(error),
            analysis_id=analysis_id,
        )

        raise HTTPException(
            status_code=500,
            detail=(
                "Impossible d'enregistrer "
                f"le PDF : {error}"
            ),
        )

    threading.Thread(
        target=run_pdf_analysis_worker,
        args=(
            analysis_id,
            paths,
            filename,
            created_at,
            use_ai,
            None,
        ),
        daemon=True,
    ).start()

    return {
        "ok": True,
        "analysis_id": analysis_id,
        "session_id": analysis_id,
    }


# =============================================================================
# RÉANALYSER UN PDF SAUVEGARDÉ
# =============================================================================

@app.post(
    "/api/analyses/{analysis_id}/reanalyze"
)
def reanalyze_saved_pdf(
    analysis_id: str,
    use_ai: bool = Form(True),
):
    global CURRENT_SESSION
    global CURRENT_ANALYSIS_ID

    analysis_id = validate_analysis_id(
        analysis_id
    )

    paths = get_analysis_paths(
        analysis_id
    )

    if not paths["pdf"].exists():
        raise HTTPException(
            status_code=404,
            detail="PDF source introuvable.",
        )

    if not paths["manifest"].exists():
        raise HTTPException(
            status_code=404,
            detail="Analyse introuvable.",
        )

    old_manifest = read_json_file(
        paths["manifest"]
    )

    reserve_job(
        analysis_id,
        "Nouvelle analyse du PDF sauvegardé...",
    )

    with STATE_LOCK:
        CURRENT_SESSION = None
        CURRENT_ANALYSIS_ID = None

    old_manifest.update(
        {
            "status": "processing",
            "updated_at": utc_now(),
            "error": "",
        }
    )

    atomic_write_json(
        paths["manifest"],
        old_manifest,
    )

    threading.Thread(
        target=run_pdf_analysis_worker,
        args=(
            analysis_id,
            paths,
            old_manifest.get(
                "filename",
                paths["pdf"].name,
            ),
            old_manifest.get(
                "created_at",
                utc_now(),
            ),
            use_ai,
            old_manifest,
        ),
        daemon=True,
    ).start()

    return {
        "ok": True,
        "analysis_id": analysis_id,
    }


# =============================================================================
# RÉINITIALISER LE SUIVI
# =============================================================================

def reset_session_tracking(
    session: dict,
) -> dict:
    """
    Retire les coches et exclusions manuelles.
    Recalcule les exclusions automatiques depuis la configuration actuelle.
    """
    for item in session.get("items", []):
        item["checked"] = False
        item["manual_excluded"] = False
        item["manual_previous_state"] = None
        item["auto_exclusion_overridden"] = False

        reason = calculate_default_exclusion_reason(
            item
        )

        item["default_exclude_reason"] = reason
        item["excluded"] = bool(reason)
        item["exclude_source"] = (
            "auto"
            if reason
            else None
        )
        item["exclude_reason"] = reason or ""

        if (
            reason
            and item.get("ai_status") == "pending"
        ):
            item["ai_status"] = "skipped"

        elif (
            not reason
            and item.get("scope") != "military"
            and item.get("category") != "Carte"
            and not item.get("is_pagination")
            and not item.get("summary")
            and item.get("ai_status") == "skipped"
        ):
            item["ai_status"] = "pending"

    recompute_summaries(session)

    return session


def run_reset_worker(
    analysis_id: str,
    session: dict,
    use_ai: bool,
) -> None:
    try:
        if use_ai:
            run_ai_enrichment(
                session,
                project_dir=BASE_DIR,
                on_progress=lambda percentage, message:
                    set_job(
                        progress=percentage,
                        message=message,
                        analysis_id=analysis_id,
                    ),
                start_pct=10,
            )

        save_analysis_session(
            session,
            make_current=True,
            status="ready",
        )

        set_job(
            running=False,
            progress=100,
            message="Suivi réinitialisé.",
            error=None,
            analysis_id=analysis_id,
        )

    except Exception as error:
        traceback.print_exc()

        set_job(
            running=False,
            progress=0,
            message="Erreur lors de la réinitialisation.",
            error=str(error),
            analysis_id=analysis_id,
        )


@app.post(
    "/api/analyses/{analysis_id}/reset-tracking"
)
def reset_saved_tracking(
    analysis_id: str,
    use_ai: bool = Form(True),
):
    analysis_id = validate_analysis_id(
        analysis_id
    )

    with STATE_LOCK:
        if JOB_STATE["running"]:
            raise HTTPException(
                status_code=409,
                detail="Un traitement est déjà en cours.",
            )

    session = load_analysis_from_disk(
        analysis_id
    )

    reset_session_tracking(session)

    session["last_opened_at"] = utc_now()

    reserve_job(
        analysis_id,
        "Réinitialisation du suivi...",
    )

    save_analysis_session(
        session,
        make_current=True,
        status=(
            "processing"
            if use_ai
            else "ready"
        ),
    )

    threading.Thread(
        target=run_reset_worker,
        args=(
            analysis_id,
            session,
            use_ai,
        ),
        daemon=True,
    ).start()

    return {
        "ok": True,
        "analysis_id": analysis_id,
    }


# =============================================================================
# RELANCER GEMINI
# =============================================================================

def run_retry_ai_worker(
    analysis_id: str,
    session: dict,
) -> None:
    try:
        run_ai_enrichment(
            session,
            project_dir=BASE_DIR,
            on_progress=lambda percentage, message:
                set_job(
                    progress=percentage,
                    message=message,
                    analysis_id=analysis_id,
                ),
            start_pct=10,
        )

        save_analysis_session(
            session,
            make_current=True,
            status="ready",
        )

        set_job(
            running=False,
            progress=100,
            message="Relance IA terminée.",
            error=None,
            analysis_id=analysis_id,
        )

    except Exception as error:
        traceback.print_exc()

        set_job(
            running=False,
            progress=0,
            message="Erreur pendant la relance IA.",
            error=str(error),
            analysis_id=analysis_id,
        )


@app.post("/api/retry-ai")
def retry_ai():
    with STATE_LOCK:
        if JOB_STATE["running"]:
            raise HTTPException(
                status_code=409,
                detail="Un traitement est déjà en cours.",
            )

        if CURRENT_SESSION is None:
            raise HTTPException(
                status_code=404,
                detail="Aucune analyse ouverte.",
            )

        session = CURRENT_SESSION

        analysis_id = (
            CURRENT_ANALYSIS_ID
            or session.get("analysis_id")
            or session.get("session_id")
        )

    if not analysis_id:
        raise HTTPException(
            status_code=400,
            detail="Identifiant d'analyse actif absent.",
        )

    reserve_job(
        analysis_id,
        "Relance de Gemini sur les blocs en échec...",
    )

    threading.Thread(
        target=run_retry_ai_worker,
        args=(
            analysis_id,
            session,
        ),
        daemon=True,
    ).start()

    return {
        "ok": True,
        "analysis_id": analysis_id,
    }


# =============================================================================
# COCHER UNE MODIFICATION
# =============================================================================

@app.post("/api/item/{uid}/check")
def set_item_checked(
    uid: str,
    body: CheckPayload,
):
    with STATE_LOCK:
        if JOB_STATE["running"]:
            raise HTTPException(
                status_code=409,
                detail="Un traitement est en cours.",
            )

        if CURRENT_SESSION is None:
            raise HTTPException(
                status_code=404,
                detail="Aucune analyse ouverte.",
            )

        target = next(
            (
                item
                for item in CURRENT_SESSION["items"]
                if item.get("uid") == uid
            ),
            None,
        )

        if target is None:
            raise HTTPException(
                status_code=404,
                detail="Élément introuvable.",
            )

        target["checked"] = (
            bool(body.checked)
            and not target.get("excluded")
        )

        recompute_summaries(
            CURRENT_SESSION
        )

        save_analysis_session(
            CURRENT_SESSION,
            make_current=True,
            status="ready",
        )

        return {
            "ok": True,
            "item": target,
            "kpis": CURRENT_SESSION["kpis"],
        }


# =============================================================================
# ÉCARTER OU RESTAURER UNE MODIFICATION
# =============================================================================

@app.post("/api/item/{uid}/exclude")
def set_item_excluded(
    uid: str,
    body: ExcludePayload,
):
    with STATE_LOCK:
        if JOB_STATE["running"]:
            raise HTTPException(
                status_code=409,
                detail="Un traitement est en cours.",
            )

        if CURRENT_SESSION is None:
            raise HTTPException(
                status_code=404,
                detail="Aucune analyse ouverte.",
            )

        target = next(
            (
                item
                for item in CURRENT_SESSION["items"]
                if item.get("uid") == uid
            ),
            None,
        )

        if target is None:
            raise HTTPException(
                status_code=404,
                detail="Élément introuvable.",
            )

        if body.excluded:
            if not target.get("manual_excluded"):
                target["manual_previous_state"] = {
                    "excluded": bool(
                        target.get("excluded")
                    ),
                    "checked": bool(
                        target.get("checked")
                    ),
                    "exclude_source": target.get(
                        "exclude_source"
                    ),
                    "exclude_reason": target.get(
                        "exclude_reason",
                        "",
                    ),
                    "auto_exclusion_overridden": bool(
                        target.get(
                            "auto_exclusion_overridden",
                            False,
                        )
                    ),
                }

            target["checked"] = False
            target["excluded"] = True
            target["manual_excluded"] = True
            target["exclude_source"] = "manual"
            target["exclude_reason"] = (
                "Supprimé manuellement"
            )

        else:
            previous_state = target.get(
                "manual_previous_state"
            )

            if (
                target.get("manual_excluded")
                and previous_state
            ):
                target["excluded"] = (
                    previous_state["excluded"]
                )

                target["checked"] = (
                    previous_state["checked"]
                )

                target["exclude_source"] = (
                    previous_state["exclude_source"]
                )

                target["exclude_reason"] = (
                    previous_state["exclude_reason"]
                )

                target[
                    "auto_exclusion_overridden"
                ] = previous_state[
                    "auto_exclusion_overridden"
                ]

                target["manual_excluded"] = False
                target["manual_previous_state"] = None

            else:
                if (
                    target.get("exclude_source")
                    == "auto"
                ):
                    target[
                        "auto_exclusion_overridden"
                    ] = True

                target["manual_excluded"] = False
                target["manual_previous_state"] = None
                target["excluded"] = False
                target["exclude_source"] = None
                target["exclude_reason"] = ""

                if (
                    target.get("scope")
                    != "military"
                    and not target.get("summary")
                    and target.get("category")
                    != "Carte"
                    and not target.get("is_pagination")
                ):
                    target["ai_status"] = "pending"

        recompute_summaries(
            CURRENT_SESSION
        )

        save_analysis_session(
            CURRENT_SESSION,
            make_current=True,
            status="ready",
        )

        return {
            "ok": True,
            "item": target,
            "kpis": CURRENT_SESSION["kpis"],
            "ad_summary": CURRENT_SESSION[
                "ad_summary"
            ],
            "enroute_summary": CURRENT_SESSION[
                "enroute_summary"
            ],
        }


# =============================================================================
# APERÇU D'UNE PAGE PDF
# =============================================================================

@app.get("/api/page/{session_id}/{page_num}")
def get_page_image(
    session_id: str,
    page_num: int,
    box: str | None = Query(None),
):
    session_id = validate_analysis_id(
        session_id
    )

    with STATE_LOCK:
        if (
            CURRENT_SESSION is None
            or CURRENT_SESSION.get("session_id")
            != session_id
        ):
            raise HTTPException(
                status_code=404,
                detail="Cette analyse n'est pas ouverte.",
            )

        pdf_path = Path(
            CURRENT_SESSION.get(
                "pdf_path",
                "",
            )
        )

    if not pdf_path.exists():
        raise HTTPException(
            status_code=404,
            detail="Fichier PDF introuvable.",
        )

    highlight_box = None

    if box:
        try:
            values = [
                float(value)
                for value in box.split(",")
            ]

            if len(values) == 4:
                highlight_box = values

        except ValueError:
            highlight_box = None

    image = render_page_png(
        pdf_path,
        page_num=page_num,
        highlight_box=highlight_box,
    )

    return Response(
        content=image,
        media_type="image/png",
        headers={
            "Cache-Control": "no-store",
        },
    )


# =============================================================================
# ARRÊTER LE SERVEUR
# =============================================================================

def request_server_shutdown():
    if UVICORN_SERVER is not None:
        UVICORN_SERVER.should_exit = True


@app.post("/api/shutdown")
def shutdown_application():
    with STATE_LOCK:
        if JOB_STATE["running"]:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Un traitement est en cours. "
                    "Attends sa fin avant d'arrêter l'application."
                ),
            )

    if UVICORN_SERVER is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "Le serveur n'a pas été lancé "
                "directement par web_app.py."
            ),
        )

    threading.Timer(
        0.25,
        request_server_shutdown,
    ).start()

    return {
        "ok": True,
        "message": "Arrêt du serveur demandé.",
    }


# =============================================================================
# LANCEMENT LOCAL
# =============================================================================

if __name__ == "__main__":
    print()
    print(
        ">>> IVAO AIRAC Analyzer lancé sur : "
        "http://127.0.0.1:8000"
    )
    print(
        ">>> Utilise le bouton d'arrêt ou "
        "Ctrl+C pour arrêter l'application."
    )
    print()

    threading.Timer(
        1.2,
        lambda: webbrowser.open(
            "http://127.0.0.1:8000"
        ),
    ).start()

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=8000,
        log_level="warning",
    )

    UVICORN_SERVER = uvicorn.Server(
        config
    )

    try:
        UVICORN_SERVER.run()

    except (
        KeyboardInterrupt,
        asyncio.CancelledError,
    ):
        print(
            "\n>>> IVAO AIRAC Analyzer arrêté."
        )

    finally:
        UVICORN_SERVER = None