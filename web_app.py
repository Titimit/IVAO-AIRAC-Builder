import asyncio
import hashlib
import json
import os
import pymupdf
import re
import shutil
import sys
import threading
import time
import uuid
import webbrowser
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import uvicorn

from airac_engine import (
    build_base_store,
    classify_tag,
    _is_unnamed_suppression,
    compare_item_to_base,
    extract_airac_pdf,
    extract_surrounding_labels,
    extract_page_reference,
    find_base_page,
    load_base_meta,
    load_excluded_chapters,
    load_excluded_data_rules,
    load_military_oaci,
    merge_pages_to_base,
    normalize_cycle,
    current_airac_cycle,
    format_cycle_label,
    is_cycle_stale,
    preview_base_merge,
    read_gemini_api_key,
    recompute_summaries,
    recover_pending_merge,
    regenerate_item_summary,
    render_page_png,
    row_cache_key,
    DEFAULT_TAG_COLORS,
    run_ai_enrichment,
    TAGS,
    TAG_A_VERIFIER,
    test_gemini_api_key,
)
from aurora_check import analyze_items as aurora_analyze_items
from aurora_check import build_sector_index as aurora_build_index
from volumes import (
    DEFAULT_VOLUME_ID,
    VOLUMES_FILE_NAME,
    default_volume,
    get_volume,
    load_volumes,
    public_volume,
    resolve_volume,
    save_volumes,
    validate_volumes,
    volume_id_from_session,
)

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"

# Version de l'application (a mettre a jour a chaque release, en
# parallele de CFBundleShortVersionString dans airac_builder.spec).
# Sert a la detection de nouvelle version cote client (voir _update_info).
APP_VERSION = "1.2.5"


def _resolve_data_dir() -> Path:
    """Dossier de données persistant (base, sessions, configs, cache…).

    Ordre de résolution :
    1. variable d'environnement ``IVAO_DATA_DIR`` ;
    2. le dossier du projet s'il contient déjà des données (migration
       douce : comportement strictement inchangé en développement) —
       ignoré en mode packagé (``sys.frozen``), le bundle étant en
       lecture seule ;
    3. le dossier standard de l'OS (Application Support / %APPDATA%…).
    """
    override = os.environ.get("IVAO_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()

    if not getattr(sys, "frozen", False):
        for marker in ("base", ".sessions", ".env"):
            if (BASE_DIR / marker).exists():
                return BASE_DIR

    if sys.platform == "darwin":
        return (
            Path.home()
            / "Library"
            / "Application Support"
            / "IVAO-AIRAC-Builder"
        )
    if sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA") or str(Path.home())
        return Path(appdata) / "IVAO-AIRAC-Builder"
    return Path.home() / ".local" / "share" / "ivao-airac-builder"


DATA_DIR = _resolve_data_dir()
SESSIONS_DIR = DATA_DIR / ".sessions"
ANALYSES_DIR = SESSIONS_DIR / "analyses"
CATALOG_FILE = SESSIONS_DIR / "catalog.json"
LEGACY_SESSION_FILE = SESSIONS_DIR / "last_session.json"
CACHE_IA_FILE = DATA_DIR / "cache_ia_airac.json"
BASE_STORE = DATA_DIR / "base"
LEGACY_BASE_STORE = DATA_DIR / "base"
VOLUMES_FILE = DATA_DIR / VOLUMES_FILE_NAME

DATA_DIR.mkdir(parents=True, exist_ok=True)
SESSIONS_DIR.mkdir(exist_ok=True)
ANALYSES_DIR.mkdir(exist_ok=True)


def _seed_default_configs() -> None:
    """Copie les configs livrées avec l'app vers le dossier de données.

    Sans effet en développement (les deux dossiers sont identiques) :
    seuls les fichiers absents du dossier de données sont amorcés,
    jamais écrasés ensuite.
    """
    if DATA_DIR == BASE_DIR:
        return
    for name in (
        "aerodromes_militaires.txt",
        "chapitres_exclus.txt",
        "donnees_exclues.txt",
        VOLUMES_FILE_NAME,
    ):
        source = BASE_DIR / name
        target = DATA_DIR / name
        if not target.exists() and source.exists():
            try:
                shutil.copyfile(source, target)
            except Exception:
                pass


_seed_default_configs()


def find_free_port(preferred: int = 8000) -> int:
    """Port libre sur 127.0.0.1 : le préféré s'il est disponible, sinon un
    port libre attribué par le système."""
    import socket

    for candidate in (preferred, 0):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", candidate))
                return int(sock.getsockname()[1])
            except OSError:
                continue
    return preferred


# =============================================================================
# DÉTECTION DE NOUVELLE VERSION (GitHub Releases, vérification en arrière-plan)
# =============================================================================

_GITHUB_REPO = "Titimit/IVAO-AIRAC-Builder"
_UPDATE_TTL_SECONDS = 6 * 3600
_UPDATE_RETRY_SECONDS = 60
_UPDATE_CACHE = {"checked_at": 0.0, "attempted_at": 0.0, "info": None, "refreshing": False}
_UPDATE_LOCK = threading.Lock()


def _version_tuple(version):
    """Clé de comparaison pour des versions type « 1.2.1 »."""
    parts = []
    for chunk in str(version).lstrip("vV").split("."):
        digits = "".join(c for c in chunk if c.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def _ssl_context():
    """Contexte SSL avec les certificats certifi embarqués si présents.

    Indispensable en app packagée (PyInstaller) : le magasin de
    certificats par défaut du Python figé ne trouve pas de CA sur la
    machine de l'utilisateur, et tout appel HTTPS échoue alors
    (constaté : la détection de mise à jour ne répondait jamais
    depuis l'app téléchargée sur macOS).
    """
    import ssl

    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _is_ssl_cert_error(error) -> bool:
    """True si l'exception (ou sa cause) est un échec de vérification SSL."""
    import ssl

    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ssl.SSLCertVerificationError):
            return True
        current = (
            getattr(current, "reason", None)
            or current.__cause__
            or current.__context__
        )
    return False


def _fetch_latest_release():
    """Dernière release GitHub (tag + URL) ou None si indisponible."""
    import urllib.request

    url = f"https://api.github.com/repos/{_GITHUB_REPO}/releases/latest"
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "IVAO-AIRAC-Builder",
        },
    )
    # Essai principal avec les certificats certifi ; repli sur le
    # magasin système uniquement si la vérification du certificat
    # échoue (proxy d'entreprise avec CA privée, par exemple) —
    # jamais sur un simple échec HTTP, pour ne pas marteler l'API.
    try:
        primary_context = _ssl_context()
    except Exception:
        primary_context = None
    contexts = [primary_context, None] if primary_context is not None else [None]

    data = None
    for index, context in enumerate(contexts):
        try:
            with urllib.request.urlopen(
                request, timeout=8, context=context
            ) as response:
                data = json.loads(response.read())
            break
        except Exception as error:
            if index == 0 and _is_ssl_cert_error(error):
                continue
            return None

    if data is None:
        return None
    tag = str(data.get("tag_name") or "").lstrip("vV")
    if not tag:
        return None
    return {
        "latest_version": tag,
        "release_url": (
            data.get("html_url")
            or f"https://github.com/{_GITHUB_REPO}/releases/latest"
        ),
        "update_available": _version_tuple(tag) > _version_tuple(APP_VERSION),
    }


def _refresh_update_cache() -> None:
    fresh = _fetch_latest_release()
    with _UPDATE_LOCK:
        _UPDATE_CACHE["attempted_at"] = time.time()
        if fresh is not None:
            _UPDATE_CACHE["info"] = fresh
            _UPDATE_CACHE["checked_at"] = _UPDATE_CACHE["attempted_at"]
        _UPDATE_CACHE["refreshing"] = False


def _update_cache_stale(now=None) -> bool:
    """Un rafraîchissement est-il nécessaire ?

    Succès : cache de 6 h. Échec (aucune info) : nouvel essai après
    _UPDATE_RETRY_SECONDS seulement — jamais 6 h d'échec figé.
    """
    if now is None:
        now = time.time()
    if _UPDATE_CACHE["info"] is None:
        return now - _UPDATE_CACHE["attempted_at"] > _UPDATE_RETRY_SECONDS
    return now - _UPDATE_CACHE["checked_at"] > _UPDATE_TTL_SECONDS


def _update_info() -> dict:
    """Info de mise à jour en cache (6 h) ; rafraîchit en arrière-plan
    sans jamais bloquer la réponse de /api/status."""
    with _UPDATE_LOCK:
        info = _UPDATE_CACHE["info"]
        stale = _update_cache_stale()
        if stale and not _UPDATE_CACHE["refreshing"]:
            _UPDATE_CACHE["refreshing"] = True
            threading.Thread(target=_refresh_update_cache, daemon=True).start()
    if info is None:
        return {
            "latest_version": None,
            "release_url": None,
            "update_available": False,
        }
    return info


def known_base_stores() -> list[Path]:
    """Bases connues : France (``base/``) + sous-dossiers des autres volumes."""
    stores = [BASE_STORE]
    try:
        if BASE_STORE.exists():
            for child in sorted(BASE_STORE.iterdir()):
                if child.is_dir() and (
                    (child / "base.json").exists()
                    or (child / ".merge_stage").exists()
                ):
                    stores.append(child)
    except Exception:
        pass
    return stores


def _cleanup_stale_import_files() -> int:
    """Supprime les PDF temporaires d'import orphelins (.base_import_*.pdf).

    Un import interrompu (application fermée, processus tué) ne peut pas
    atteindre le nettoyage en fin de worker : sans purge, la copie du
    PDF source (potentiellement des centaines de Mo) reste dans le
    dossier de données. Appelé au démarrage et avant chaque import —
    moments où aucun import ne peut être en cours dans ce processus.
    """
    removed = 0

    try:
        candidates = list(DATA_DIR.glob(".base_import_*.pdf"))
    except Exception:
        return 0

    for path in candidates:
        try:
            path.unlink(missing_ok=True)
            removed += 1
        except Exception:
            pass

    return removed


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Cycle de vie de l'application (remplace on_event, déprécié)."""
    # Au démarrage : termine (ou annule) un merge de base interrompu (tous
    # volumes confondus), pour ne jamais laisser une base incohérente.
    for store in known_base_stores():
        try:
            recover_pending_merge(store)
        except Exception:
            pass

    # Purge des PDF temporaires d'import laissés par un processus tué
    # pendant un import (le worker n'a jamais atteint son finally).
    try:
        _cleanup_stale_import_files()
    except Exception:
        pass

    yield


app = FastAPI(
    title="IVAO — AIRAC Builder",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

STATE_LOCK = threading.Lock()
JOB_STATE = {"running": False, "progress": 0, "message": "Prêt", "error": None}
CURRENT_SESSION: dict | None = None

ANALYSIS_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")


class ExcludePayload(BaseModel):
    excluded: bool


class CheckPayload(BaseModel):
    checked: bool


class ExcelPayload(BaseModel):
    excel_logged: bool


class TagPayload(BaseModel):
    tag: str = ""


class ReanalyzePayload(BaseModel):
    keep_manual: bool = False
    use_ai: bool = True


# =============================================================================
# STOCKAGE MULTI-ANALYSES (.sessions/catalog.json + .sessions/analyses/<id>/)
# =============================================================================

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def atomic_write_json(path: Path, data) -> None:
    """Écrit un JSON de façon atomique (écriture temporaire puis remplacement)."""
    temp_path = path.with_name(path.name + ".tmp")
    temp_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(temp_path, path)


def get_analysis_dir(analysis_id: str) -> Path:
    if not ANALYSIS_ID_RE.fullmatch(analysis_id):
        raise HTTPException(status_code=400, detail="Identifiant d'analyse invalide.")
    return ANALYSES_DIR / analysis_id


def analysis_session_file(analysis_id: str) -> Path:
    return get_analysis_dir(analysis_id) / "session.json"


def analysis_pdf_file(analysis_id: str) -> Path:
    return get_analysis_dir(analysis_id) / "source.pdf"


def public_session(session: dict) -> dict:
    return {k: v for k, v in session.items() if k != "pdf_path"}


# =============================================================================
# VOLUMES eAIP (France métropolitaine + outre-mer)
# =============================================================================

def load_volume_registry() -> list[dict]:
    return load_volumes(DATA_DIR)


def resolve_volume_strict(volume_id: str | None = None) -> dict:
    """Volume demandé — 400 explicite si l'identifiant est inconnu."""
    try:
        return resolve_volume(DATA_DIR, volume_id, load_volume_registry())
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err


def resolve_session_volume(session: dict) -> dict:
    """Volume d'une session existante (repli tolérant sur le défaut)."""
    registry = load_volume_registry()
    try:
        return resolve_volume(
            DATA_DIR, volume_id_from_session(session), registry
        )
    except ValueError:
        return default_volume(registry)


def base_store_for_volume(volume: dict) -> Path:
    """Dossier de base du volume.

    La France garde ``BASE_STORE`` (historique, et les tests qui le
    redirigent) ; les autres volumes vivent dans ``base/<volume>/`` —
    ou sous ``BASE_STORE/<volume>/`` quand ``BASE_STORE`` est redirigé.
    """
    if volume["id"] == DEFAULT_VOLUME_ID:
        return BASE_STORE
    if BASE_STORE != LEGACY_BASE_STORE:
        return BASE_STORE / volume["id"]
    return DATA_DIR / str(volume["base_dir"])


def base_store_for_id(volume_id: str | None = None) -> Path:
    return base_store_for_volume(resolve_volume_strict(volume_id))


def session_volume_fields(session: dict) -> dict:
    """Champs volume publics d'une session (catalogue, badges, API)."""
    volume = resolve_session_volume(session)
    return {
        "volume_id": volume["id"],
        "volume_label": volume["label"],
        "volume_short_label": volume.get("short_label") or volume["label"],
    }


def ensure_session_volume(session: dict) -> dict:
    """Inscrit le volume dans la session (et ses métadonnées).

    Les anciennes sessions sans volume sont rattachées à la France —
    aucun déplacement de fichiers n'est nécessaire.
    """
    volume = resolve_session_volume(session)
    fields = {
        "volume_id": volume["id"],
        "volume_label": volume["label"],
        "volume_short_label": volume.get("short_label") or volume["label"],
    }
    session.update(fields)
    meta = session.setdefault("meta", {})
    if isinstance(meta, dict):
        meta.update(fields)
    return volume


def catalog_entry_from_session(session: dict) -> dict:
    metadata = session.get("meta", {})
    items = session.get("items", [])
    return {
        "analysis_id": session.get("analysis_id")
        or session.get("session_id"),
        **session_volume_fields(session),
        "filename": session.get("filename", ""),
        "full_cycle": metadata.get("full_cycle", ""),
        "short_cycle": metadata.get("short_cycle", ""),
        "eff_date": metadata.get("eff_date", ""),
        "total_pages": session.get("total_pages", 0),
        "item_count": len(items),
        "checked_count": sum(
            1
            for item in items
            if item.get("checked") and not item.get("excluded")
        ),
        "created_at": session.get("created_at", ""),
        "updated_at": session.get("updated_at", ""),
        "last_opened_at": session.get("last_opened_at", ""),
        "status": "ready",
    }


def sorted_catalog_entries(catalog: dict) -> list:
    """Analyses triées de la plus récemment utilisée à la plus ancienne."""
    return sorted(
        catalog.get("analyses", []),
        key=lambda entry: (
            entry.get("last_opened_at")
            or entry.get("created_at")
            or ""
        ),
        reverse=True,
    )


def load_catalog() -> dict:
    """Charge le catalogue en ignorant les analyses manquantes.

    Un catalogue absent, vide ou illisible est reconstruit à partir du
    contenu de `.sessions/analyses/`.
    """
    entries = []
    if CATALOG_FILE.exists():
        try:
            raw = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
            entries = [
                entry
                for entry in raw.get("analyses", [])
                if isinstance(entry, dict) and entry.get("analysis_id")
            ]
        except Exception:
            entries = []

    valid: dict[str, dict] = {}
    for entry in entries:
        analysis_id = str(entry["analysis_id"])
        if (
            ANALYSIS_ID_RE.fullmatch(analysis_id)
            and analysis_session_file(analysis_id).exists()
            and analysis_pdf_file(analysis_id).exists()
        ):
            valid[analysis_id] = entry

    # Complète avec les analyses présentes sur le disque mais absentes
    # du catalogue (catalogue perdu, analyse copiée, etc.).
    for session_path in sorted(ANALYSES_DIR.glob("*/session.json")):
        analysis_id = session_path.parent.name
        if analysis_id in valid:
            continue
        if not ANALYSIS_ID_RE.fullmatch(analysis_id):
            continue
        if not analysis_pdf_file(analysis_id).exists():
            continue
        try:
            data = json.loads(session_path.read_text(encoding="utf-8"))
            if "items" not in data:
                continue
            data["analysis_id"] = analysis_id
            valid[analysis_id] = catalog_entry_from_session(data)
        except Exception:
            continue

    return {"version": 1, "analyses": list(valid.values())}


def save_catalog(catalog: dict) -> None:
    atomic_write_json(CATALOG_FILE, catalog)


def upsert_catalog_entry(session: dict) -> None:
    catalog = load_catalog()
    entry = catalog_entry_from_session(session)
    catalog["analyses"] = [
        existing
        for existing in catalog.get("analyses", [])
        if existing.get("analysis_id") != entry["analysis_id"]
    ] + [entry]
    save_catalog(catalog)


def config_snapshot(volume_id: str | None = None) -> dict:
    """Configuration actuellement utilisée, archivée avec l'analyse.

    La clé API Gemini reste dans `.env` et n'est jamais copiée ici.
    ``volume_id`` sélectionne les fichiers de surcharge propres au volume.
    """
    volume = resolve_volume_strict(volume_id)
    military_oaci = sorted(
        load_military_oaci(DATA_DIR, volume["id"])
    )
    excluded_chapters = load_excluded_chapters(DATA_DIR, volume["id"])
    excluded_data_rules = load_excluded_data_rules(DATA_DIR, volume["id"])
    return {
        "volume_id": volume["id"],
        "volume_label": volume["label"],
        "military_oaci": military_oaci,
        "excluded_chapters": [
            {"prefix": prefix, "reason": reason}
            for prefix, reason in excluded_chapters
        ],
        "excluded_data_rules": [
            {"pattern": pattern, "reason": reason}
            for pattern, reason in excluded_data_rules
        ],
    }


def annotate_item_states(session: dict) -> None:
    """Complète les champs de suivi manuel/auto des éléments extrait."""
    try:
        military_oaci = load_military_oaci(
            Path(str(session.get("project_dir") or DATA_DIR)),
            volume_id_from_session(session),
        )
    except Exception:
        military_oaci = set()

    for item in session.get("items", []):
        item.setdefault("checked", False)
        item.setdefault("excel_logged", False)
        if item.get("exclude_source") == "auto":
            item["default_exclude_reason"] = (
                item.get("exclude_reason", "")
                or item.get("default_exclude_reason", "")
            )
        else:
            item.setdefault("default_exclude_reason", "")
        item.setdefault("manual_excluded", False)
        item.setdefault("auto_exclusion_overridden", False)
        item.setdefault("manual_previous_state", None)

        # Migration « importance » → tag + reclassement par les règles
        # courantes. Le classement est déterministe : reclasser un tag
        # automatique ne change rien tant que les règles ne bougent pas,
        # et un tag manuel est conservé tel quel.
        item.pop("importance", None)
        item["tag_auto"] = classify_tag(item, military_oaci)
        if not item.get("tag_manuel"):
            item["tag"] = item["tag_auto"]
        item.setdefault("tag_manuel", False)


def persist_session(session: dict) -> None:
    """Écrit `session.json` et met à jour le catalogue (sans changer la session active)."""
    analysis_id = (
        session.get("analysis_id") or session.get("session_id") or ""
    )
    if not ANALYSIS_ID_RE.fullmatch(str(analysis_id)):
        raise HTTPException(status_code=500, detail="Analyse sans identifiant valide.")
    session["analysis_id"] = analysis_id
    ensure_session_volume(session)
    session["updated_at"] = now_iso()
    analysis_dir = get_analysis_dir(analysis_id)
    analysis_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(analysis_dir / "session.json", session)
    upsert_catalog_entry(session)


def save_session(session: dict) -> None:
    """Persistance immédiate + activation de la session."""
    global CURRENT_SESSION
    CURRENT_SESSION = session
    persist_session(session)


def load_analysis_session(analysis_id: str) -> dict:
    """Charge l'état sauvegardé d'une analyse SANS relancer PyMuPDF ni Gemini."""
    session_path = analysis_session_file(analysis_id)
    if not session_path.exists():
        raise HTTPException(status_code=404, detail="Analyse introuvable.")
    try:
        data = json.loads(session_path.read_text(encoding="utf-8"))
    except Exception as err:
        raise HTTPException(
            status_code=500,
            detail=f"Session illisible : {err}",
        )
    if "items" not in data:
        raise HTTPException(
            status_code=500,
            detail="Session illisible (contenu inattendu).",
        )

    pdf_path = analysis_pdf_file(analysis_id)
    if pdf_path.exists():
        data["pdf_path"] = str(pdf_path)
    elif not Path(data.get("pdf_path", "")).exists():
        raise HTTPException(
            status_code=404,
            detail="Le PDF source de cette analyse est introuvable.",
        )

    ensure_session_volume(data)
    for item in data["items"]:
        item.setdefault("checked", False)
    annotate_item_states(data)
    data["analysis_id"] = analysis_id
    data["session_id"] = data.get("session_id") or analysis_id
    return data


def open_analysis(analysis_id: str) -> dict:
    """Ouvre une analyse sauvegardée : rechargement des données et du PDF source."""
    global CURRENT_SESSION
    data = load_analysis_session(analysis_id)
    recompute_summaries(data)
    data["last_opened_at"] = now_iso()
    CURRENT_SESSION = data
    save_session(data)
    return data


def migrate_legacy_session() -> None:
    """Importe l'ancienne logique « dernière session » dans le stockage multi-analyses."""
    if not LEGACY_SESSION_FILE.exists():
        return
    try:
        data = json.loads(LEGACY_SESSION_FILE.read_text(encoding="utf-8"))
    except Exception:
        return

    session_id = data.get("session_id")
    if (
        not session_id
        or not ANALYSIS_ID_RE.fullmatch(str(session_id))
        or "items" not in data
    ):
        return

    if analysis_session_file(session_id).exists():
        LEGACY_SESSION_FILE.rename(SESSIONS_DIR / "last_session.json.migrated")
        return

    pdf_path = Path(data.get("pdf_path", ""))
    if not pdf_path.exists():
        candidates = sorted(SESSIONS_DIR.glob(f"{session_id}_*.pdf"))
        pdf_path = candidates[0] if candidates else Path()
    if not pdf_path.exists():
        return  # Sans PDF source, la migration est impossible : on laisse tel quel.

    analysis_dir = get_analysis_dir(session_id)
    analysis_dir.mkdir(parents=True, exist_ok=True)
    shutil.move(str(pdf_path), str(analysis_pdf_file(session_id)))
    data["pdf_path"] = str(analysis_pdf_file(session_id))
    data["analysis_id"] = session_id
    annotate_item_states(data)
    data.setdefault("created_at", now_iso())
    data.setdefault("last_opened_at", data.get("created_at"))
    atomic_write_json(analysis_session_file(session_id), data)
    upsert_catalog_entry(data)
    LEGACY_SESSION_FILE.rename(SESSIONS_DIR / "last_session.json.migrated")


migrate_legacy_session()


# =============================================================================
# SUIVI MANUEL / RÉINITIALISATION
# =============================================================================

def item_signature(item: dict, volume_id: str | None = None) -> str:
    """Empreinte stable d'un élément, utilisée pour conserver les décisions
    manuelles lors d'une réanalyse (les uid sont des numéros de séquence).

    Le volume préfixe l'empreinte hors France : les mêmes références
    existent dans chaque eAIP et ne doivent jamais se télescoper.
    """
    effective_volume = str(
        volume_id or item.get("volume_id") or DEFAULT_VOLUME_ID
    ).strip().lower()
    parts = []
    if effective_volume != DEFAULT_VOLUME_ID:
        parts.append(effective_volume)
    parts.extend(
        [
            str(item.get("ref_aip", "")),
            str(item.get("page_label", "")),
            str(item.get("category", "")),
            str(item.get("action", "")),
            str(item.get("extrait_brut", ""))[:400],
        ]
    )
    raw = "|".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def capture_manual_states(
    items: list,
    volume_id: str | None = None,
) -> dict:
    states = {}
    for item in items:
        if (
            item.get("checked")
            or item.get("manual_excluded")
            or item.get("auto_exclusion_overridden")
            or item.get("tag_manuel")
        ):
            states[item_signature(item, volume_id)] = {
                "checked": bool(item.get("checked")),
                "manual_excluded": bool(item.get("manual_excluded")),
                "auto_exclusion_overridden": bool(
                    item.get("auto_exclusion_overridden")
                ),
                "tag": item.get("tag"),
                "tag_manuel": bool(item.get("tag_manuel")),
            }
    return states


def apply_manual_states(session: dict, states: dict) -> None:
    volume_id = volume_id_from_session(session)
    for item in session.get("items", []):
        state = states.get(item_signature(item, volume_id))
        if not state:
            continue

        if state["manual_excluded"]:
            item["excluded"] = True
            item["exclude_source"] = "manual"
            item["exclude_reason"] = "Supprimé manuellement"
            item["manual_excluded"] = True
            item["auto_exclusion_overridden"] = False
            item["checked"] = False
        elif (
            state["auto_exclusion_overridden"]
            and item.get("default_exclude_reason")
        ):
            item["excluded"] = False
            item["exclude_source"] = None
            item["exclude_reason"] = ""
            item["manual_excluded"] = False
            item["auto_exclusion_overridden"] = True
            if (
                item.get("ai_status") == "skipped"
                and item.get("scope") != "military"
            ):
                item["ai_status"] = "pending"

        if state["checked"] and not item.get("excluded"):
            item["checked"] = True

        if state.get("tag_manuel"):
            item["tag"] = state.get("tag") or item.get("tag")
            item["tag_manuel"] = True


def evict_cache_keys(keys: list) -> None:
    """Retire du cache IA les synthèses réinitialisées pour permettre
    une vraie relance des modèles."""
    if not keys:
        return
    try:
        cache = (
            json.loads(CACHE_IA_FILE.read_text(encoding="utf-8"))
            if CACHE_IA_FILE.exists()
            else {}
        )
    except Exception:
        return

    changed = False
    for key in keys:
        if key in cache:
            del cache[key]
            changed = True

    if changed:
        atomic_write_json(CACHE_IA_FILE, cache)


def apply_reset_tracking(session: dict) -> None:
    """Réinitialise le suivi : décoche tout, restaure les exclusions
    manuelles, conserve les exclusions automatiques configurées et
    efface les synthèses IA."""
    cache_keys = []

    for item in session.get("items", []):
        item["checked"] = False

        # « Réinitialiser le suivi » remet aussi les tags à zéro.
        item["tag"] = item.get("tag_auto") or TAG_A_VERIFIER
        item["tag_manuel"] = False

        default_reason = item.get("default_exclude_reason", "")
        manual = item.get("manual_excluded") or item.get("exclude_source") == "manual"
        overridden = item.get("auto_exclusion_overridden", False)

        if manual or overridden:
            if default_reason:
                # L'exclusion automatique configurée est conservée.
                item["excluded"] = True
                item["exclude_source"] = "auto"
                item["exclude_reason"] = default_reason
            else:
                item["excluded"] = False
                item["exclude_source"] = None
                item["exclude_reason"] = ""
                if (
                    item.get("ai_status") == "skipped"
                    and item.get("scope") != "military"
                ):
                    item["ai_status"] = "pending"
            item["manual_excluded"] = False
            item["auto_exclusion_overridden"] = False
            item["manual_previous_state"] = None

        if item.get("ai_status") in ("done", "failed"):
            cache_keys.append(
                row_cache_key(item, volume_id_from_session(session))
            )
            item["summary"] = ""
            item["ai_status"] = (
                "skipped"
                if item.get("excluded") or item.get("scope") == "military"
                else "pending"
            )

    recompute_summaries(session)
    evict_cache_keys(cache_keys)


def set_job(running: bool | None = None, progress: float | None = None, message: str | None = None, error: str | None = None):
    with STATE_LOCK:
        if running is not None:
            JOB_STATE["running"] = running
        if progress is not None:
            JOB_STATE["progress"] = progress
        if message is not None:
            JOB_STATE["message"] = message
        JOB_STATE["error"] = error


def guard_no_running_job(detail: str) -> None:
    with STATE_LOCK:
        if JOB_STATE["running"]:
            raise HTTPException(status_code=409, detail=detail)


def empty_bulletin_message(session: dict) -> str:
    """Message « bulletin vide » d'une extraction, sinon chaîne vide.

    Cas fréquent outre-mer : le BMJ annonce explicitement qu'il n'y a
    aucune modification — on ne crée alors aucune analyse vide.
    """
    meta = session.get("meta") or {}
    if meta.get("empty_bulletin") and meta.get("empty_message"):
        return str(meta["empty_message"])
    return ""


# =============================================================================
# ROUTES
# =============================================================================

@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/status")
def get_status():
    update = _update_info()
    with STATE_LOCK:
        return {
            **JOB_STATE,
            "version": APP_VERSION,
            # Identité de l'instance : permet à app_window de ne réutiliser
            # un serveur existant que s'il s'agit du même type d'app
            # (packagée vs dev) et de la même version — jamais mélanger
            # l'app téléchargée avec le serveur de développement du dépôt.
            "packaged": bool(getattr(sys, "frozen", False)),
            "data_dir": str(DATA_DIR),
            "update": update,
            "has_session": CURRENT_SESSION is not None,
            "active_analysis_id": (
                CURRENT_SESSION.get("analysis_id")
                if CURRENT_SESSION
                else None
            ),
            "active_volume_id": (
                volume_id_from_session(CURRENT_SESSION)
                if CURRENT_SESSION
                else None
            ),
        }


@app.get("/api/volumes")
def list_volumes():
    """Registre des volumes eAIP (menu de démarrage + Paramètres)."""
    registry = load_volume_registry()
    return {
        "volumes": [public_volume(volume) for volume in registry],
        "default_volume_id": default_volume(registry)["id"],
    }


@app.get("/api/catalog")
def get_catalog(volume_id: str | None = Query(None)):
    catalog = load_catalog()
    entries = sorted_catalog_entries(catalog)

    # Les anciennes entrées du catalogue n'ont pas encore de volume :
    # on les rattache au volume par défaut sans réécrire le fichier.
    registry = load_volume_registry()
    fallback = default_volume(registry)
    for entry in entries:
        volume = (
            get_volume(registry, entry.get("volume_id"))
            or fallback
        )
        entry["volume_id"] = volume["id"]
        entry.setdefault("volume_label", volume["label"])
        entry.setdefault(
            "volume_short_label",
            volume.get("short_label") or volume["label"],
        )

    if volume_id and volume_id != "all":
        wanted = volume_id.strip().lower()
        entries = [
            entry
            for entry in entries
            if str(entry.get("volume_id") or DEFAULT_VOLUME_ID).lower()
            == wanted
        ]
    return {
        "analyses": entries,
        "active_analysis_id": (
            CURRENT_SESSION.get("analysis_id")
            if CURRENT_SESSION
            else None
        ),
        "active_volume_id": (
            volume_id_from_session(CURRENT_SESSION)
            if CURRENT_SESSION
            else None
        ),
    }


@app.get("/api/session")
def get_session():
    if not CURRENT_SESSION:
        raise HTTPException(status_code=404, detail="Aucune analyse chargée.")
    return public_session(CURRENT_SESSION)


@app.post("/api/analyses/{analysis_id}/open")
def open_analysis_route(analysis_id: str):
    """Reprend une analyse sauvegardée sans relancer l'extraction ni l'IA."""
    guard_no_running_job("Un traitement est en cours : réessaie dans un instant.")
    session = open_analysis(analysis_id)
    return public_session(session)


@app.delete("/api/analyses/{analysis_id}")
def delete_analysis(analysis_id: str):
    """Supprime définitivement l'état sauvegardé ET le PDF source."""
    global CURRENT_SESSION
    guard_no_running_job(
        "Un traitement est en cours : impossible de supprimer maintenant."
    )
    analysis_dir = get_analysis_dir(analysis_id)
    if not analysis_dir.exists():
        raise HTTPException(status_code=404, detail="Analyse introuvable.")

    shutil.rmtree(analysis_dir)

    catalog = load_catalog()
    catalog["analyses"] = [
        entry
        for entry in catalog.get("analyses", [])
        if entry.get("analysis_id") != analysis_id
    ]
    save_catalog(catalog)

    if CURRENT_SESSION and (
        CURRENT_SESSION.get("analysis_id") == analysis_id
        or CURRENT_SESSION.get("session_id") == analysis_id
    ):
        _drop_analysis_cache(CURRENT_SESSION.get("session_id"), analysis_id)
        CURRENT_SESSION = None
    else:
        _drop_analysis_cache(analysis_id)

    return {"ok": True}


@app.post("/api/analyses/{analysis_id}/reset-tracking")
def reset_tracking(analysis_id: str):
    """Réinitialise le suivi d'une analyse (coches, exclusions manuelles, IA)."""
    guard_no_running_job(
        "Un traitement est en cours : impossible de réinitialiser maintenant."
    )
    session = open_analysis(analysis_id)
    apply_reset_tracking(session)
    save_session(session)
    return public_session(session)


@app.post("/api/analyses/{analysis_id}/reanalyze")
def reanalyze(analysis_id: str, body: ReanalyzePayload):
    """Relance l'extraction du PDF source avec les paramètres actuellement configurés."""
    guard_no_running_job("Une analyse est déjà en cours.")
    session_path = analysis_session_file(analysis_id)
    if not session_path.exists() or not analysis_pdf_file(analysis_id).exists():
        raise HTTPException(status_code=404, detail="Analyse introuvable.")

    set_job(running=True, progress=2, message=f"Réanalyse de {analysis_id}...", error=None)

    def worker():
        try:
            previous = load_analysis_session(analysis_id)
            # Les images en cache ne valent plus rien : la réextraction peut
            # produire d'autres coordonnées d'encadrés.
            _drop_analysis_cache(analysis_id, previous.get("session_id"))
            volume_id = volume_id_from_session(previous)
            saved_states = (
                capture_manual_states(
                    previous.get("items", []), volume_id
                )
                if body.keep_manual
                else {}
            )
            previous_created_at = previous.get("created_at")

            session = extract_airac_pdf(
                Path(previous["pdf_path"]),
                session_id=analysis_id,
                on_progress=lambda p, m: set_job(progress=p, message=m),
                project_dir=DATA_DIR,
                volume_id=volume_id,
            )
            empty_message = empty_bulletin_message(session)
            if empty_message:
                set_job(
                    running=False,
                    progress=0,
                    message="Bulletin sans modification",
                    error=empty_message,
                )
                return
            annotate_item_states(session)
            session["filename"] = (
                previous.get("filename") or session.get("filename", "")
            )
            session["analysis_id"] = analysis_id
            session["use_ai"] = body.use_ai
            session["config_snapshot"] = config_snapshot(volume_id)
            session["created_at"] = previous_created_at or now_iso()
            session["last_opened_at"] = now_iso()

            if saved_states:
                apply_manual_states(session, saved_states)

            recompute_summaries(session)
            save_session(session)

            if body.use_ai:
                session = run_ai_enrichment(
                    session,
                    project_dir=DATA_DIR,
                    on_progress=lambda p, m: set_job(progress=p, message=m),
                    start_pct=45,
                )
                save_session(session)
            else:
                set_job(progress=100, message="Réanalyse terminée (mode sans IA).")
            set_job(running=False, progress=100)
        except Exception as err:
            set_job(
                running=False,
                progress=0,
                message="Erreur pendant la réanalyse.",
                error=str(err),
            )

    threading.Thread(target=worker, daemon=True).start()
    return {"ok": True, "analysis_id": analysis_id}


@app.post("/api/analyze")
async def analyze_pdf(
    file: UploadFile = File(...),
    use_ai: bool = Form(True),
    volume_id: str = Form(DEFAULT_VOLUME_ID),
):
    guard_no_running_job("Une analyse est déjà en cours.")
    volume = resolve_volume_strict(volume_id)

    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Merci de déposer un fichier .pdf.")

    analysis_id = uuid.uuid4().hex
    safe_name = Path(file.filename).name
    saved_pdf = analysis_pdf_file(analysis_id)
    saved_pdf.parent.mkdir(parents=True, exist_ok=True)
    saved_pdf.write_bytes(await file.read())

    set_job(running=True, progress=2, message=f"Chargement de {safe_name}...", error=None)

    def worker():
        try:
            session = extract_airac_pdf(
                saved_pdf,
                session_id=analysis_id,
                on_progress=lambda p, m: set_job(progress=p, message=m),
                project_dir=DATA_DIR,
                volume_id=volume["id"],
            )
            empty_message = empty_bulletin_message(session)
            if empty_message:
                shutil.rmtree(saved_pdf.parent, ignore_errors=True)
                set_job(
                    running=False,
                    progress=0,
                    message="Bulletin sans modification",
                    error=empty_message,
                )
                return
            annotate_item_states(session)
            session["filename"] = safe_name
            session["analysis_id"] = analysis_id
            session["use_ai"] = use_ai
            session["config_snapshot"] = config_snapshot(volume["id"])
            session["created_at"] = now_iso()
            session["last_opened_at"] = now_iso()
            save_session(session)
            if use_ai:
                session = run_ai_enrichment(
                    session,
                    project_dir=DATA_DIR,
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
    return {"ok": True, "session_id": analysis_id, "analysis_id": analysis_id}


@app.post("/api/retry-ai")
def retry_ai():
    guard_no_running_job("Un traitement est déjà en cours.")
    if not CURRENT_SESSION:
        raise HTTPException(status_code=404, detail="Aucune session active.")

    set_job(running=True, progress=5, message="Relance de Gemini sur les blocs en attente/échec...", error=None)

    def worker():
        try:
            updated = run_ai_enrichment(
                CURRENT_SESSION,
                project_dir=DATA_DIR,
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


@app.post("/api/item/{uid}/excel")
def set_item_excel_logged(uid: str, body: ExcelPayload):
    """Marque une modification comme reportée (ou non) dans le fichier Excel."""
    if not CURRENT_SESSION:
        raise HTTPException(status_code=404, detail="Aucune session active.")

    with STATE_LOCK:
        target = next((it for it in CURRENT_SESSION["items"] if it["uid"] == uid), None)
        if not target:
            raise HTTPException(status_code=404, detail="Élément introuvable.")

        target["excel_logged"] = bool(body.excel_logged)
        save_session(CURRENT_SESSION)
        return {
            "ok": True,
            "item": target,
        }


@app.post("/api/item/{uid}/tag")
def set_item_tag(uid: str, body: TagPayload):
    """Change le tag (nature) d'une modif — ou rétablit le classement
    automatique avec {"tag": ""}. Conservé dans la sauvegarde d'analyse."""
    if not CURRENT_SESSION:
        raise HTTPException(status_code=404, detail="Aucune session active.")

    with STATE_LOCK:
        target = next((it for it in CURRENT_SESSION["items"] if it["uid"] == uid), None)
        if not target:
            raise HTTPException(status_code=404, detail="Élément introuvable.")

        requested = (body.tag or "").strip()
        if requested:
            if requested not in TAGS:
                raise HTTPException(status_code=400, detail="Tag inconnu.")
            target["tag"] = requested
            target["tag_manuel"] = True
        else:
            target["tag"] = target.get("tag_auto") or TAG_A_VERIFIER
            target["tag_manuel"] = False

        recompute_summaries(CURRENT_SESSION)
        save_session(CURRENT_SESSION)
        return {
            "ok": True,
            "item": target,
            "kpis": CURRENT_SESSION["kpis"],
        }


@app.get("/api/tags")
def list_available_tags():
    """Les 12 tags avec leurs couleurs effectives
    (palette par défaut + personnalisations de parametres.json)."""
    overrides = _read_prefs().get("tag_colors") or {}
    return {
        "tags": list(TAGS),
        "colors": {
            tag: overrides.get(tag, DEFAULT_TAG_COLORS.get(tag, "#64748b"))
            for tag in TAGS
        },
        "defaults": dict(DEFAULT_TAG_COLORS),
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
            target["manual_excluded"] = True
            target["auto_exclusion_overridden"] = False
            target["manual_previous_state"] = None
        else:
            default_reason = target.get("default_exclude_reason", "")
            target["excluded"] = False
            target["exclude_source"] = None
            target["exclude_reason"] = ""
            target["manual_excluded"] = False
            target["auto_exclusion_overridden"] = bool(default_reason)
            target["manual_previous_state"] = None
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


REGEN_IN_FLIGHT: set[str] = set()


def friendly_ai_error(err: Exception) -> str:
    """Traduit les erreurs Gemini en message clair et actionnable."""
    text = str(err)
    lowered = text.lower()

    if (
        "401" in text
        or "unauthenticated" in lowered
        or "api key not valid" in lowered
        or "access_token_type" in lowered
    ):
        return (
            "La clé API Gemini est refusée par Google (401). "
            "Le fichier .env doit contenir une clé Google AI Studio valide : "
            "une ligne GEMINI_API_KEY=AIza… récupérable gratuitement sur "
            "aistudio.google.com/apikey. Après modification, redémarre l'application."
        )

    if (
        "429" in lowered
        or "quota" in lowered
        or "resource_exhausted" in lowered
    ):
        return (
            "Quota Gemini atteint ou dépassé (429). "
            "Réessaie plus tard, ou vérifie les quotas de ta clé sur "
            "aistudio.google.com."
        )

    if "absente" in lowered:
        return text

    if len(text) > 300:
        text = text[:300] + "…"

    return f"Échec de la relance IA : {text}"


@app.post("/api/item/{uid}/regenerate")
def regenerate_item(uid: str):
    """Relance l'IA sur une seule ligne : remplace durablement son résumé.

    Le cache IA n'est pas modifié (la nouvelle version reste propre à
    l'analyse ouverte) ; seule la ligne visée est régénérée.
    """
    guard_no_running_job("Un traitement est déjà en cours.")
    if not CURRENT_SESSION:
        raise HTTPException(status_code=404, detail="Aucune session active.")

    with STATE_LOCK:
        session = CURRENT_SESSION
        target = next((it for it in session["items"] if it["uid"] == uid), None)
        if not target:
            raise HTTPException(status_code=404, detail="Élément introuvable.")
        if (
            target.get("scope") == "military"
            or target.get("category") == "Carte"
            or target.get("is_pagination")
        ):
            raise HTTPException(
                status_code=400,
                detail="Cette ligne ne prend pas de synthèse IA.",
            )
        if uid in REGEN_IN_FLIGHT:
            raise HTTPException(
                status_code=409,
                detail="Une relance est déjà en cours pour cette ligne.",
            )
        REGEN_IN_FLIGHT.add(uid)

    try:
        new_summary = regenerate_item_summary(
            target,
            project_dir=DATA_DIR,
            volume_id=volume_id_from_session(session),
        )
    except Exception as err:
        with STATE_LOCK:
            REGEN_IN_FLIGHT.discard(uid)
        print(f"[regenerate:{uid}] erreur brute : {err}", flush=True)
        raise HTTPException(
            status_code=502,
            detail=friendly_ai_error(err),
        )

    with STATE_LOCK:
        REGEN_IN_FLIGHT.discard(uid)
        target["summary"] = new_summary
        target["ai_status"] = "done"
        recompute_summaries(session)
        if CURRENT_SESSION is session:
            save_session(session)
        else:
            # L'analyse n'est plus la session active : on persiste sans réactiver.
            persist_session(session)
        return {
            "ok": True,
            "item": target,
            "kpis": session["kpis"],
            "ad_summary": session["ad_summary"],
            "enroute_summary": session["enroute_summary"],
        }


# --- Cache mémoire des rendus de pages, rattaché à chaque analyse ---
# Chaque analyse (session_id) conserve ses dernières images PNG en mémoire,
# ainsi que son document pymupdf ouvert. Rien n'est persisté : le cache est
# vidé à la suppression / réanalyse de l'analyse et au redémarrage du serveur.
PAGE_CACHE_MAX = 24  # images conservées par analyse (les plus récentes)
PAGE_CACHE_GLOBAL_MAX = 72  # plafond global de sécurité (~ 3 analyses chaudes)
PAGE_CACHE_LOCK = threading.Lock()  # protège les dictionnaires de cache
RENDER_LOCK = threading.Lock()  # serialise les rendus et le PDF ouvert
PAGE_CACHE: OrderedDict[str, "OrderedDict[str, bytes]"] = OrderedDict()
OPEN_DOC_ID: str | None = None
OPEN_DOC = None  # pymupdf.Document maintenu ouvert pour la session active
CACHE_GENERATION = 0  # incrémenté à chaque purge (anti-insertion périmée)


def _drop_analysis_cache(*session_ids: str | None) -> None:
    """Vide le cache d'images et ferme le PDF ouvert des analyses visées."""
    global CACHE_GENERATION, OPEN_DOC, OPEN_DOC_ID

    wanted = {sid for sid in session_ids if sid}

    with RENDER_LOCK:
        with PAGE_CACHE_LOCK:
            CACHE_GENERATION += 1

            for sid in wanted:
                PAGE_CACHE.pop(sid, None)

            if OPEN_DOC is not None and OPEN_DOC_ID in wanted:
                try:
                    OPEN_DOC.close()
                except Exception:
                    pass

                OPEN_DOC = None
                OPEN_DOC_ID = None


def _get_open_doc(session_id: str, pdf_path: Path):
    """Document pymupdf maintenu ouvert pour la session active.

    À appeler en tenant RENDER_LOCK.
    """
    global OPEN_DOC, OPEN_DOC_ID

    if OPEN_DOC is not None and OPEN_DOC_ID == session_id:
        return OPEN_DOC

    if OPEN_DOC is not None:
        try:
            OPEN_DOC.close()
        except Exception:
            pass

    OPEN_DOC = pymupdf.open(pdf_path)
    OPEN_DOC_ID = session_id

    return OPEN_DOC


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

    cache_key = f"{page_num}|{box or ''}"

    with PAGE_CACHE_LOCK:
        generation = CACHE_GENERATION
        analysis_cache = PAGE_CACHE.get(session_id)
        if analysis_cache is not None and cache_key in analysis_cache:
            png = analysis_cache.pop(cache_key)
            analysis_cache[cache_key] = png
            PAGE_CACHE.move_to_end(session_id)
            return Response(
                content=png,
                media_type="image/png",
                headers={"Cache-Control": "no-store"},
            )

    with RENDER_LOCK:
        doc = _get_open_doc(session_id, pdf_path)
        png = render_page_png(
            pdf_path,
            page_num=page_num,
            highlight_box=highlight,
            doc=doc,
        )

    with PAGE_CACHE_LOCK:
        # Si une purge a eu lieu pendant le rendu, ne pas insérer un résultat périmé.
        if generation == CACHE_GENERATION:
            analysis_cache = PAGE_CACHE.setdefault(session_id, OrderedDict())
            analysis_cache[cache_key] = png
            while len(analysis_cache) > PAGE_CACHE_MAX:
                analysis_cache.popitem(last=False)
            PAGE_CACHE.move_to_end(session_id)
            while sum(len(c) for c in PAGE_CACHE.values()) > PAGE_CACHE_GLOBAL_MAX:
                PAGE_CACHE.popitem(last=False)

    return Response(content=png, media_type="image/png", headers={"Cache-Control": "no-store"})


# --- Base de référence (cycle précédent) : magasin de pages + comparaison ---
# Le dossier base/ conserve la dernière version connue de chaque page AIP
# (image JPEG + texte), indexée par référence. Il est alimenté par un import
# initial (gros PDF) puis par des transferts depuis les analyses ; chaque
# écriture précise son numéro de cycle AIRAC (rappel mensuel de mise à jour).


class BaseTransferPayload(BaseModel):
    analysis_id: str
    cycle: str


def _year_hint(*values) -> int | None:
    """Première année (AAAA) trouvée dans les valeurs fournies, sinon None."""
    for value in values:
        for token in str(value or "").replace("/", " ").split():
            if len(token) == 4 and token.isdigit():
                return int(token)
    return None


def base_status_payload(volume_id: str | None = None) -> dict:
    volume = resolve_volume_strict(volume_id)
    store = base_store_for_volume(volume)
    meta = load_base_meta(store) or {}
    loaded = bool(meta) and (store / "index.json").exists()
    cycle_num = int(meta.get("cycle_num") or 0)

    ops = meta.get("ops") or []

    # Libellés canoniques « N/AAAA » (les opérations anciennes sans année
    # sont complétées avec la date de l'opération).
    cycle_label = format_cycle_label(
        meta.get("cycle", ""),
        meta.get("updated_at", ""),
    )

    last_op = dict(ops[-1]) if ops else {}
    if last_op:
        last_op["cycle"] = format_cycle_label(
            last_op.get("cycle", ""),
            last_op.get("at", ""),
        )

    # Rappel de mise à jour : la base n'est « pas à jour » que si son cycle
    # (année, numéro) est strictement antérieur au cycle AIRAC en cours
    # (cadence de 28 jours) — être en avance n'est jamais un retard.
    current_label, current_num = current_airac_cycle()

    stale = bool(
        loaded
        and is_cycle_stale(cycle_label, cycle_num)
    )

    return {
        "loaded": loaded,
        "volume_id": volume["id"],
        "volume_label": volume["label"],
        "volume_short_label": volume.get("short_label") or volume["label"],
        "cycle": cycle_label,
        "cycle_num": cycle_num,
        "page_count": meta.get("page_count", 0),
        "created_at": meta.get("created_at", ""),
        "updated_at": meta.get("updated_at", ""),
        "last_op": last_op,
        "current_month": datetime.now().month,
        "current_cycle": current_label,
        "current_cycle_num": current_num,
        "stale": stale,
    }


@app.get("/api/base/status")
def api_base_status(volume_id: str | None = Query(None)):
    return base_status_payload(volume_id)


@app.post("/api/base/import")
async def api_base_import(
    file: UploadFile = File(...),
    cycle: str = Form(...),
    volume_id: str = Form(DEFAULT_VOLUME_ID),
):
    """Import initial : remplace la base du volume par la découpe du PDF."""
    guard_no_running_job("Un traitement est déjà en cours.")
    volume = resolve_volume_strict(volume_id)
    base_store = base_store_for_volume(volume)

    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Merci de fournir un fichier .pdf.")

    _, cycle_num = normalize_cycle(cycle)
    if not cycle_num:
        raise HTTPException(
            status_code=400,
            detail="Numéro de cycle invalide (ex. « 12 » ou « 12/2026 »).",
        )

    _cleanup_stale_import_files()

    safe_name = Path(file.filename).name
    tmp_pdf = DATA_DIR / f".base_import_{uuid.uuid4().hex}.pdf"
    tmp_pdf.write_bytes(await file.read())

    set_job(running=True, progress=1, message="Préparation de l'import de la base...", error=None)

    def worker():
        try:
            excluded_chapters = load_excluded_chapters(DATA_DIR, volume["id"])
            result = build_base_store(
                tmp_pdf,
                base_store,
                cycle,
                on_progress=lambda p, m: set_job(progress=p, message=m),
                source_name=safe_name,
                excluded_chapters=excluded_chapters,
            )
            excluded_note = (
                f", {result['excluded']} page(s) de chapitre(s) exclu(s)"
                if result.get("excluded")
                else ""
            )
            set_job(
                running=False,
                progress=100,
                message=(
                    f"Base {volume['label']} importée : "
                    f"{result['pages']} pages "
                    f"(cycle {result['cycle']}"
                    f"{excluded_note}, "
                    f"{result['skipped']} page(s) sans référence ignorée(s))."
                ),
            )
        except Exception as err:
            set_job(
                running=False,
                progress=0,
                message="Erreur pendant l'import de la base.",
                error=str(err),
            )
        finally:
            try:
                tmp_pdf.unlink(missing_ok=True)
            except Exception:
                pass

    threading.Thread(target=worker, daemon=True).start()
    return {"ok": True}


def _validate_merge_request(body: BaseTransferPayload):
    """Analyse + cycle validés pour tout merge ; erreurs HTTP explicites.

    Le cycle saisi sans année est complété avec l'année de l'analyse
    (cycle AIRAC du document), puis l'année courante.
    """
    session_path = analysis_session_file(body.analysis_id)
    pdf_path = analysis_pdf_file(body.analysis_id)

    if not session_path.exists() or not pdf_path.exists():
        raise HTTPException(status_code=404, detail="Analyse ou PDF introuvable.")

    session = load_analysis_session(body.analysis_id)
    volume = resolve_session_volume(session)
    base_store = base_store_for_volume(volume)
    meta = session.get("meta") or {}

    cycle_label, cycle_num = normalize_cycle(
        body.cycle,
        default_year=_year_hint(
            meta.get("full_cycle"),
            meta.get("eff_date"),
        ),
    )
    if not cycle_num:
        raise HTTPException(
            status_code=400,
            detail="Numéro de cycle invalide (ex. « 12 » ou « 12/2026 »).",
        )

    return pdf_path, cycle_label, cycle_num, base_store, volume


@app.get("/api/base/history")
def api_base_history(volume_id: str | None = Query(None)):
    """Historique persistant des opérations sur la base (du plus récent au plus ancien)."""
    volume = resolve_volume_strict(volume_id)
    base_store = base_store_for_volume(volume)
    recover_pending_merge(base_store)

    meta = load_base_meta(base_store) or {}
    ops = meta.get("ops") or []

    # Libellés de cycle canoniques « N/AAAA » (legacy complété par la date).
    formatted_ops = []
    for op in ops:
        entry = dict(op)
        entry["cycle"] = format_cycle_label(
            entry.get("cycle", ""),
            entry.get("at", ""),
        )
        formatted_ops.append(entry)

    return {
        "loaded": bool(meta) and (base_store / "index.json").exists(),
        "volume_id": volume["id"],
        "volume_label": volume["label"],
        "created_at": meta.get("created_at", ""),
        "cycle": format_cycle_label(
            meta.get("cycle", ""),
            meta.get("updated_at", ""),
        ),
        "cycle_num": meta.get("cycle_num", 0),
        "page_count": meta.get("page_count", 0),
        "ops": list(reversed(formatted_ops)),
    }


def _merge_preview_warning(
    counts: dict,
    cycle_label: str,
    cycle_num: int,
    base_cycle_num: int,
    base_cycle_label: str,
) -> str:
    """Avertissements de l'aperçu de merge (texte unique, vide si aucun).

    Deux pièges signalés avant confirmation :
    - cycle demandé plus ancien que celui de la base (écrasement) ;
    - pages « en regard » ignorées : la fusion ne retient pas les
      pages d'un amendement antérieur à celui du PDF. Sur un PDF
      d'amendement, ce sont des republications sans effet ; sur un
      eAIP complet chargé comme base, ce sont les pages inchangées
      du cycle — d'où le renvoi vers « Importer le PDF de Base »,
      qui indexe toutes les pages.
    """
    warnings = []

    if base_cycle_num and cycle_num < base_cycle_num:
        warnings.append(
            f"Le cycle demandé ({cycle_label}) est plus ancien que le cycle "
            f"actuel de la base ({base_cycle_label}) : ce merge peut écraser "
            "des données plus récentes."
        )

    ignored_older = int(counts.get("ignored_older_amdt") or 0)

    if ignored_older:
        warnings.append(
            f"{ignored_older} page(s) « en regard » (amendement antérieur "
            "à celui du PDF) ne seront pas fusionnées : elles ne seront ni "
            "ajoutées ni mises à jour dans la base. Si ce PDF est un eAIP "
            "complet servant à charger un cycle entier, utilisez plutôt "
            "« Importer le PDF de Base » afin d'indexer aussi les pages "
            "inchangées."
        )

    return " ".join(warnings)


@app.post("/api/base/merge/preview")
def api_base_merge_preview(body: BaseTransferPayload):
    """Aperçu du merge : compte les pages sans rien écrire (compteurs + avertissements)."""
    pdf_path, cycle_label, cycle_num, base_store, volume = (
        _validate_merge_request(body)
    )
    recover_pending_merge(base_store)

    counts = preview_base_merge(pdf_path, base_store)
    meta = load_base_meta(base_store) or {}
    base_exists = bool(meta) and (base_store / "index.json").exists()
    base_cycle_num = int(meta.get("cycle_num") or 0)

    warning = _merge_preview_warning(
        counts,
        cycle_label,
        cycle_num,
        base_cycle_num if base_exists else 0,
        meta.get("cycle", ""),
    )

    session = load_analysis_session(body.analysis_id)

    return {
        **counts,
        "cycle": cycle_label,
        "cycle_num": cycle_num,
        "volume_id": volume["id"],
        "volume_label": volume["label"],
        "base_exists": base_exists,
        "base_cycle": meta.get("cycle", ""),
        "source_name": session.get("filename") or pdf_path.name,
        "warning": warning,
    }


@app.post("/api/base/merge")
def api_base_merge(body: BaseTransferPayload):
    """Merge : fusionne toutes les pages de l'analyse dans la base, en un seul bloc."""
    guard_no_running_job("Un traitement est déjà en cours.")
    pdf_path, cycle_label, cycle_num, base_store, volume = (
        _validate_merge_request(body)
    )
    recover_pending_merge(base_store)

    session = load_analysis_session(body.analysis_id)
    source_name = session.get("filename") or pdf_path.name

    set_job(running=True, progress=1, message="Merge des pages dans la base...", error=None)

    def worker():
        try:
            result = merge_pages_to_base(
                pdf_path,
                base_store,
                body.cycle,
                on_progress=lambda p, m: set_job(progress=p, message=m),
                source_name=source_name,
            )
            merge_message = (
                f"Merge terminé (cycle {result['cycle']}) : "
                f"{result['updated']} page(s) mise(s) à jour, "
                f"{result['added']} page(s) ajoutée(s), "
                f"{result['skipped_no_ref']} page(s) sans référence ignorée(s), "
                f"{result['skipped_older_amdt']} page(s) en regard non fusionnée(s)."
            )

            if result["skipped_older_amdt"]:
                merge_message += (
                    " Si ce PDF est un cycle eAIP complet, réimportez-le via "
                    "« Importer le PDF de Base » pour indexer aussi les pages "
                    "inchangées."
                )

            set_job(
                running=False,
                progress=100,
                message=merge_message,
            )
        except Exception as err:
            set_job(
                running=False,
                progress=0,
                message="Erreur pendant le merge vers la base.",
                error=str(err),
            )

    threading.Thread(target=worker, daemon=True).start()
    return {
        "ok": True,
        "cycle": cycle_label,
        "volume_id": volume["id"],
    }


@app.delete("/api/base")
def api_base_delete(volume_id: str | None = Query(None)):
    """Supprime la base du volume demandé (confirmation gérée par l'interface).

    La base France vit directement dans ``base/`` : sa suppression ne retire
    que ses propres fichiers (index, pages, staging) et préserve les
    sous-dossiers des autres volumes.
    """
    guard_no_running_job(
        "Un traitement est en cours : impossible de supprimer la base maintenant."
    )
    volume = resolve_volume_strict(volume_id)
    base_store = base_store_for_volume(volume)
    if volume["id"] == DEFAULT_VOLUME_ID:
        for name in ("index.json", "base.json"):
            target = base_store / name
            if target.exists():
                target.unlink()
        for name in ("pages", ".merge_stage"):
            target = base_store / name
            if target.exists():
                shutil.rmtree(target)
    elif base_store.exists():
        shutil.rmtree(base_store)
    return {"ok": True, "volume_id": volume["id"]}


@app.get("/api/base/image")
def api_base_image(
    ref: str = Query(...),
    volume_id: str | None = Query(None),
):
    """Image JPEG de la page de base (aperçu de la comparaison)."""
    base_store = base_store_for_id(volume_id)
    entry = find_base_page(base_store, ref)
    if not entry:
        raise HTTPException(status_code=404, detail="Page introuvable dans la base.")

    image_path = base_store / entry["image"]
    if not image_path.exists():
        raise HTTPException(status_code=404, detail="Image de la page introuvable.")

    return Response(
        content=image_path.read_bytes(),
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store"},
    )


def _resolve_safe_base_path(base_store: Path, rel_path: str) -> Path:
    """Résout un chemin relatif à l'intérieur de la base (lecture seule).

    Rejette tout chemin absolu ou tentative de remontée hors du dossier
    de base (path traversal).
    """
    raw = (rel_path or "").replace("\\", "/").strip("/")
    if not raw:
        return base_store.resolve()

    if "\x00" in raw:
        raise HTTPException(status_code=400, detail="Chemin invalide.")

    root = base_store.resolve()
    target = (root / raw).resolve()

    try:
        target.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=403, detail="Accès hors de la base refusé.")

    return target


@app.get("/api/base/browse")
def api_base_browse(
    volume_id: str | None = Query(None),
    path: str = Query(""),
):
    """Exploration en lecture seule des dossiers/fichiers d'une base de volume."""
    volume = resolve_volume_strict(volume_id)
    base_store = base_store_for_volume(volume)
    meta = load_base_meta(base_store) if base_store.exists() else None
    all_volumes = [
        {
            "id": v["id"],
            "label": v["label"],
            "has_base": base_store_for_volume(v).exists()
            and (base_store_for_volume(v) / "base.json").exists(),
        }
        for v in load_volumes(DATA_DIR)
    ]

    if not base_store.exists():
        return {
            "volume_id": volume["id"],
            "volume_label": volume["label"],
            "volumes": all_volumes,
            "exists": False,
            "meta": None,
            "path": "",
            "parent": None,
            "entries": [],
        }

    target = _resolve_safe_base_path(base_store, path)
    if not target.exists():
        raise HTTPException(status_code=404, detail="Dossier introuvable dans la base.")
    if not target.is_dir():
        raise HTTPException(status_code=400, detail="Le chemin demandé n'est pas un dossier.")

    root = base_store.resolve()
    rel_current = "" if target == root else target.relative_to(root).as_posix()
    parent_rel = (
        None
        if target == root
        else ("" if target.parent == root else target.parent.relative_to(root).as_posix())
    )

    dirs: list[dict] = []
    files: list[dict] = []

    for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        if child.name.startswith("."):
            continue
        try:
            stat = child.stat()
        except OSError:
            continue
        child_rel = child.relative_to(root).as_posix()
        modified = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(
            timespec="seconds"
        )
        if child.is_dir():
            dirs.append(
                {
                    "name": child.name,
                    "path": child_rel,
                    "type": "dir",
                    "size": None,
                    "ext": "",
                    "modified": modified,
                }
            )
        elif child.is_file():
            files.append(
                {
                    "name": child.name,
                    "path": child_rel,
                    "type": "file",
                    "size": stat.st_size,
                    "ext": child.suffix.lower().lstrip("."),
                    "modified": modified,
                }
            )

    return {
        "volume_id": volume["id"],
        "volume_label": volume["label"],
        "volumes": all_volumes,
        "exists": True,
        "meta": meta,
        "path": rel_current,
        "parent": parent_rel,
        "entries": dirs + files,
    }


@app.get("/api/base/file")
def api_base_file(
    volume_id: str | None = Query(None),
    path: str = Query(...),
):
    """Lecture seule d'un fichier de la base (image, texte ou JSON)."""
    base_store = base_store_for_id(volume_id)
    if not base_store.exists():
        raise HTTPException(status_code=404, detail="Base introuvable.")

    target = _resolve_safe_base_path(base_store, path)
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Fichier introuvable dans la base.")

    ext = target.suffix.lower()
    media_types = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".txt": "text/plain; charset=utf-8",
        ".json": "application/json; charset=utf-8",
    }
    media_type = media_types.get(ext, "application/octet-stream")

    return Response(
        content=target.read_bytes(),
        media_type=media_type,
        headers={"Cache-Control": "no-store"},
    )


# Comparaisons en cours par ligne : uid → instant de départ (monotonic).
# Une entrée plus vieille que COMPARE_IN_FLIGHT_TIMEOUT_S est périmée :
# l'appel IA est borné, mais si un fil restait bloqué, la ligne ne doit
# pas rester verrouillée indéfiniment (« déjà en cours » à vie).
COMPARE_IN_FLIGHT: dict[str, float] = {}
COMPARE_IN_FLIGHT_TIMEOUT_S = 900.0


@app.post("/api/item/{uid}/compare")
def compare_item(uid: str):
    """Compare la ligne sélectionnée à la page de la base (cycle précédent).

    Le type de contenu fixe l'unité comparée : les images pour les cartes,
    les textes pour les tableaux. Seule la modification de la ligne est
    comparée. En cas de référence absente / illisible ou de cas limites
    (carte créée, carte supprimée), un statut explicite est renvoyé et la
    synthèse actuelle est conservée.
    """
    guard_no_running_job("Un traitement est déjà en cours.")
    if not CURRENT_SESSION:
        raise HTTPException(status_code=404, detail="Aucune session active.")
    volume = resolve_session_volume(CURRENT_SESSION)
    base_store = base_store_for_volume(volume)
    if not (load_base_meta(base_store) or {}):
        raise HTTPException(
            status_code=400,
            detail=(
                f"Aucune base de référence chargée pour le volume "
                f"« {volume['label']} »."
            ),
        )

    with STATE_LOCK:
        session = CURRENT_SESSION
        target = next((it for it in session["items"] if it["uid"] == uid), None)
        if not target:
            raise HTTPException(status_code=404, detail="Élément introuvable.")
        if target.get("is_pagination"):
            raise HTTPException(
                status_code=400,
                detail="Les lignes de pagination ne se comparent pas.",
            )
        started_at = COMPARE_IN_FLIGHT.get(uid)
        if (
            started_at is not None
            and time.monotonic() - started_at
            < COMPARE_IN_FLIGHT_TIMEOUT_S
        ):
            raise HTTPException(
                status_code=409,
                detail="Une comparaison est déjà en cours pour cette ligne.",
            )
        COMPARE_IN_FLIGHT[uid] = time.monotonic()

    def finish(payload: dict) -> dict:
        with STATE_LOCK:
            COMPARE_IN_FLIGHT.pop(uid, None)
        return payload

    try:
        pdf_path = Path(session["pdf_path"])
        if not pdf_path.exists():
            raise HTTPException(status_code=404, detail="Fichier PDF introuvable.")

        # Référence de la page d'amendement (haut-droite), même extraction
        # que pour les pages de la base.
        with RENDER_LOCK:
            doc = _get_open_doc(session.get("session_id"), pdf_path)
            page_index = max(
                0,
                min(int(target.get("pdf_page_num") or 1) - 1, len(doc) - 1),
            )
            ref_info = extract_page_reference(doc[page_index])

        if not ref_info["ok"]:
            return finish(
                {
                    "ok": True,
                    "status": "unreadable",
                    "message": (
                        f"Référence de page illisible ({ref_info['reason']}) : "
                        "comparaison impossible, synthèse actuelle conservée."
                    ),
                    "item": target,
                }
            )

        # Carte supprimée (NIL) : pas de nouvelle version à comparer.
        action = (target.get("action") or "").lower()
        if target.get("category") == "Carte" and re.search(
            r"supprim|effac|\bnil\b", action
        ):
            return finish(
                {
                    "ok": True,
                    "status": "deleted",
                    "message": (
                        "Page supprimée indiquée dans le bulletin : "
                        "aucune nouvelle version à comparer."
                    ),
                    "item": target,
                }
            )

        entry = find_base_page(base_store, ref_info["ref"])

        if not entry:
            if target.get("category") == "Carte":
                return finish(
                    {
                        "ok": True,
                        "status": "first_version",
                        "message": (
                            f"Première version : aucune version de base "
                            f"pour « {ref_info['ref']} »."
                        ),
                        "item": target,
                    }
                )
            return finish(
                {
                    "ok": True,
                    "status": "ref_absent",
                    "message": (
                        f"Référence « {ref_info['ref']} » absente de la base : "
                        "synthèse actuelle conservée sans comparaison."
                    ),
                    "item": target,
                }
            )

        # La base et l'amendement portent la même date : probablement le
        # mauvais PDF de base (même cycle), avertissement non bloquant.
        warning = ""
        if (
            entry.get("date_iso")
            and ref_info.get("date_iso")
            and entry["date_iso"] == ref_info["date_iso"]
        ):
            warning = (
                "La page de la base porte la même date que celle de "
                f"l'amendement ({entry['date_iso']}) : la base semble du même "
                "cycle."
            )

        base_image = None
        new_image = None
        base_text = ""

        if target.get("category") == "Carte":
            image_path = base_store / entry["image"]
            if not image_path.exists():
                raise HTTPException(
                    status_code=404,
                    detail="Image de la base introuvable.",
                )
            base_image = image_path.read_bytes()

            with RENDER_LOCK:
                doc = _get_open_doc(session.get("session_id"), pdf_path)
                new_image = render_page_png(
                    pdf_path,
                    page_num=int(target.get("pdf_page_num") or 1),
                    doc=doc,
                )
        else:
            text_path = base_store / entry["text"]
            base_text = (
                text_path.read_text(encoding="utf-8") if text_path.exists() else ""
            )

        # Suppression à emplacement vide : le nom de l'élément
        # supprimé n'existe que dans la base. On donne au modèle le
        # texte complet de la page neuve et les voisins du créneau
        # pour nommer l'élément présent en base entre ces voisins et
        # absent de la nouvelle version (ex. HOMBO entre GUSON et
        # HORGO, ENR 4.4-13 cycle 01/2027).
        new_text = ""
        neighbours = None
        if _is_unnamed_suppression(target):
            with RENDER_LOCK:
                doc = _get_open_doc(session.get("session_id"), pdf_path)
                new_page = doc[page_index]
                new_text = new_page.get_text("text", sort=True)
                neighbours = extract_surrounding_labels(
                    new_page, target.get("bbox")
                )

        try:
            new_summary = compare_item_to_base(
                target,
                project_dir=DATA_DIR,
                base_text=base_text,
                base_image=base_image,
                new_image=new_image,
                base_date=entry.get("date", ""),
                new_date=ref_info.get("date", ""),
                new_text=new_text,
                neighbours=neighbours,
            )
        except Exception as err:
            with STATE_LOCK:
                COMPARE_IN_FLIGHT.pop(uid, None)
            print(f"[compare:{uid}] erreur brute : {err}", flush=True)
            raise HTTPException(status_code=502, detail=friendly_ai_error(err))

        with STATE_LOCK:
            COMPARE_IN_FLIGHT.pop(uid, None)
            target["summary"] = new_summary
            target["ai_status"] = "done"
            target["compare"] = {
                "volume_id": volume["id"],
                "ref": entry.get("ref", ref_info["ref"]),
                "date": entry.get("date", ""),
                "date_iso": entry.get("date_iso", ""),
                "at": now_iso(),
            }
            recompute_summaries(session)
            if CURRENT_SESSION is session:
                save_session(session)
            else:
                persist_session(session)
            return {
                "ok": True,
                "status": "ok",
                "item": target,
                "warning": warning,
                "base": {
                    "ref": entry.get("ref", ""),
                    "date": entry.get("date", ""),
                },
                "kpis": session["kpis"],
                "ad_summary": session["ad_summary"],
                "enroute_summary": session["enroute_summary"],
            }
    except HTTPException:
        with STATE_LOCK:
            COMPARE_IN_FLIGHT.pop(uid, None)
        raise
    except Exception as err:
        with STATE_LOCK:
            COMPARE_IN_FLIGHT.pop(uid, None)
        raise HTTPException(status_code=500, detail=str(err))


# =============================================================================
# PARAMÈTRES (panneau Paramètres du menu de démarrage)
# =============================================================================

CONFIG_DIR = DATA_DIR
ENV_FILE = DATA_DIR / ".env"
SETTINGS_PREFS_FILE = DATA_DIR / "parametres.json"

CONFIG_KINDS = {
    "militaires": {
        "filename": "aerodromes_militaires.txt",
        "title": "Terrains militaires",
        "help": (
            "Un code OACI par ligne (ex. LFBY). "
            "Une ligne commençant par # est un commentaire."
        ),
    },
    "chapitres": {
        "filename": "chapitres_exclus.txt",
        "title": "Chapitres exclus",
        "help": (
            "Une règle par ligne : PRÉFIXE | Raison "
            "(ex. AD 2.E | Cartes hors département)."
        ),
    },
    "donnees": {
        "filename": "donnees_exclues.txt",
        "title": "Motifs de données à exclure",
        "help": (
            "Une règle par ligne : MOTIF | Raison "
            "(ex. COORD | Coordonnées techniques)."
        ),
    },
    "volumes": {
        "filename": VOLUMES_FILE_NAME,
        "title": "Volumes eAIP",
        "help": (
            "JSON : un volume par eAIP (France, CAR/SAM/NAM, PAC N, PAC P, "
            "RUN…). « base_dir » de la France doit rester « base » ; les "
            "autres volumes utilisent « base/<id> ». Les champs "
            "military_file / chapters_file / data_file sont optionnels "
            "(fichiers de surcharge propres au volume)."
        ),
    },
}

DEFAULT_SETTINGS_PREFS = {
    "search_limit": 24,
    "tag_colors": {},
    "shortcuts": {},
}

# Actions personnalisables au clavier (front : SHORTCUT_ACTIONS).
SHORTCUT_ACTIONS = (
    "check",
    "exclude",
    "undo",
    "nextRow",
    "prevRow",
    "globalSearch",
    "settings",
    "help",
)


class ConfigFilePayload(BaseModel):
    content: str


class AiKeyPayload(BaseModel):
    key: str = ""


class SettingsPrefsPayload(BaseModel):
    search_limit: int
    # None = inchangé ; dict = remplace les personnalisations.
    tag_colors: dict[str, str] | None = None
    # None = inchangé ; dict action -> combinaison normalisée (ou None).
    shortcuts: dict[str, str | None] | None = None


def _config_count(kind: str) -> int:
    """Nombre d'entrées parsées dans un fichier de configuration."""
    if kind == "volumes":
        path = CONFIG_DIR / VOLUMES_FILE_NAME
        if not path.exists():
            return len(load_volume_registry())
        try:
            return len(
                validate_volumes(
                    json.loads(path.read_text(encoding="utf-8"))
                )
            )
        except Exception:
            return 0
    if kind == "militaires":
        return len(load_military_oaci(CONFIG_DIR))
    if kind == "chapitres":
        return len(load_excluded_chapters(CONFIG_DIR))
    return len(load_excluded_data_rules(CONFIG_DIR))


def _mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 10:
        return "•" * len(key)
    return f"{key[:4]}…{key[-3:]}"


def _read_prefs() -> dict:
    if SETTINGS_PREFS_FILE.exists():
        try:
            data = json.loads(
                SETTINGS_PREFS_FILE.read_text(encoding="utf-8")
            )

            if isinstance(data, dict):
                merged = dict(DEFAULT_SETTINGS_PREFS)

                merged.update(
                    {
                        key: value
                        for key, value in data.items()
                        if key in DEFAULT_SETTINGS_PREFS
                    }
                )

                return merged
        except Exception:
            pass

    return dict(DEFAULT_SETTINGS_PREFS)


@app.get("/api/settings")
def api_settings_get():
    return _read_prefs()


@app.put("/api/settings")
def api_settings_put(body: SettingsPrefsPayload):
    if not (5 <= body.search_limit <= 200):
        raise HTTPException(
            status_code=400,
            detail="La limite de résultats doit être comprise entre 5 et 200.",
        )

    if body.tag_colors is not None:
        for tag, color in body.tag_colors.items():
            if tag not in TAGS:
                raise HTTPException(
                    status_code=400,
                    detail=f"Tag inconnu : {tag}",
                )
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(color)):
                raise HTTPException(
                    status_code=400,
                    detail=f"Couleur invalide pour {tag} : {color}",
                )

    normalized_shortcuts = None
    if body.shortcuts is not None:
        normalized_shortcuts = {}
        seen_combos = {}

        for action, combo in body.shortcuts.items():
            if action not in SHORTCUT_ACTIONS:
                raise HTTPException(
                    status_code=400,
                    detail=f"Action de raccourci inconnue : {action}",
                )

            if combo is None:
                normalized_shortcuts[action] = None
                continue

            token = str(combo).strip().lower()

            if (
                not token
                or len(token) > 32
                or any(ch.isspace() for ch in token)
            ):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Combinaison invalide pour {action} : "
                        f"{combo!r}"
                    ),
                )

            if token in seen_combos:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Combinaison {token!r} déjà utilisée "
                        f"par {seen_combos[token]}."
                    ),
                )

            seen_combos[token] = action
            normalized_shortcuts[action] = token

    prefs = _read_prefs()
    prefs["search_limit"] = body.search_limit

    if body.tag_colors is not None:
        prefs["tag_colors"] = {
            tag: str(color).lower()
            for tag, color in body.tag_colors.items()
        }

    if normalized_shortcuts is not None:
        prefs["shortcuts"] = normalized_shortcuts

    SETTINGS_PREFS_FILE.write_text(
        json.dumps(prefs, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    return prefs


@app.get("/api/settings/config/{kind}")
def api_settings_config_get(kind: str):
    spec = CONFIG_KINDS.get(kind)

    if not spec:
        raise HTTPException(
            status_code=404,
            detail="Type de configuration inconnu.",
        )

    count = _config_count(kind)
    path = CONFIG_DIR / spec["filename"]

    if kind == "volumes" and not path.exists():
        content = json.dumps(
            {"volumes": load_volume_registry()},
            ensure_ascii=False,
            indent=2,
        )
    else:
        content = path.read_text(encoding="utf-8")

    return {
        "kind": kind,
        "filename": spec["filename"],
        "title": spec["title"],
        "help": spec["help"],
        "content": content,
        "count": count,
    }


@app.put("/api/settings/config/{kind}")
def api_settings_config_put(kind: str, body: ConfigFilePayload):
    spec = CONFIG_KINDS.get(kind)

    if not spec:
        raise HTTPException(
            status_code=404,
            detail="Type de configuration inconnu.",
        )

    if kind == "volumes":
        try:
            data = json.loads(body.content)
        except Exception as err:
            raise HTTPException(
                status_code=400,
                detail=f"JSON invalide : {err}",
            ) from err
        try:
            volumes = save_volumes(CONFIG_DIR, data)
        except ValueError as err:
            raise HTTPException(
                status_code=400, detail=str(err)
            ) from err
        return {"ok": True, "count": len(volumes)}

    path = CONFIG_DIR / spec["filename"]
    path.write_text(body.content, encoding="utf-8")

    return {"ok": True, "count": _config_count(kind)}


@app.get("/api/settings/ai-key")
def api_settings_ai_key_get():
    key = read_gemini_api_key(CONFIG_DIR)

    return {
        "present": bool(key),
        "key": key,
        "masked": _mask_key(key),
    }


@app.put("/api/settings/ai-key")
def api_settings_ai_key_put(body: AiKeyPayload):
    key = body.key.strip().strip('"').strip("'")

    if not key:
        raise HTTPException(
            status_code=400,
            detail=(
                "Clé vide : saisis une clé Google AI Studio "
                "(AIza…, gratuite sur aistudio.google.com/apikey)."
            ),
        )

    lines = (
        ENV_FILE.read_text(encoding="utf-8").splitlines()
        if ENV_FILE.exists()
        else []
    )

    new_lines = []
    replaced = False

    for line in lines:
        if line.startswith("GEMINI_API_KEY="):
            new_lines.append(f"GEMINI_API_KEY={key}")
            replaced = True
        else:
            new_lines.append(line)

    if not replaced:
        new_lines.append(f"GEMINI_API_KEY={key}")

    ENV_FILE.write_text(
        "\n".join(new_lines) + "\n",
        encoding="utf-8",
    )

    return {"ok": True, "masked": _mask_key(key)}


# =============================================================================
# VÉRIFICATION AURORA (onglet Relevées — import zip, snapshots, analyse)
# =============================================================================

AURORA_IMPORTS_DIR = DATA_DIR / ".aurora_imports"
AURORA_MAX_ZIP_BYTES = 100 * 1024 * 1024
AURORA_MAX_UNCOMPRESSED_BYTES = 500 * 1024 * 1024
AURORA_MAX_ENTRIES = 20000


class AuroraAnalyzePayload(BaseModel):
    uids: list[str] | None = None
    use_ai: bool = False


class AuroraDeletePayload(BaseModel):
    snapshot_id: str


class AuroraSelectPayload(BaseModel):
    snapshot_id: str | None = None


def _aurora_snapshot_dir(snapshot_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", snapshot_id or ""):
        raise HTTPException(status_code=400, detail="Snapshot invalide.")
    return AURORA_IMPORTS_DIR / snapshot_id


def _aurora_load_manifest(snapshot_id: str) -> dict:
    directory = _aurora_snapshot_dir(snapshot_id)
    manifest_path = directory / "manifest.json"
    if not manifest_path.exists():
        raise HTTPException(status_code=404, detail="Snapshot Aurora introuvable.")
    try:
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        raise HTTPException(status_code=500, detail="Manifeste du snapshot illisible.")


def _aurora_guessed_cycle(name: str) -> str | None:
    match = re.search(r"(\d{1,2})[-_/]?(\d{2,4})\b", name or "")
    if not match:
        return None
    number, year = match.group(1), match.group(2)
    if len(year) == 2:
        year = "20" + year
    return f"{int(number)}/{year}"


def _aurora_current_cycle_compatible(name: str) -> bool:
    guessed = _aurora_guessed_cycle(name)
    if not guessed:
        return True
    try:
        current = format_cycle_label(current_airac_cycle())
    except Exception:
        return True
    return guessed == current


def _aurora_public(manifest: dict) -> dict:
    sector = manifest.get("sector_dir") or ""
    counts = manifest.get("counts") or {}
    return {
        "snapshot_id": manifest.get("snapshot_id", ""),
        "zip_name": manifest.get("zip_name", ""),
        "imported_at": manifest.get("imported_at", ""),
        "sha256": (manifest.get("sha256") or "")[:12],
        "sector_dir": sector,
        "entry_count": manifest.get("entry_count", 0),
        "sector_file_count": manifest.get("sector_file_count", 0),
        "counts": counts,
        "guessed_cycle": manifest.get("guessed_cycle"),
        "cycle_compatible": manifest.get("cycle_compatible", True),
        "duplicate": manifest.get("duplicate", False),
    }


def _aurora_find_sector_root_in_zip(zf) -> tuple[str, int]:
    candidates = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        parts = Path(info.filename).parts
        for i, part in enumerate(parts):
            if part.lower() == "sectorfiles":
                prefix = "/".join(parts[: i + 1])
                candidates.append(prefix)
                break
    if not candidates:
        return "", 0
    # Préférer le préfixe le plus court (dossier SectorFiles le plus haut).
    candidates.sort(key=len)
    prefix = candidates[0]
    count = sum(
        1
        for info in zf.infolist()
        if not info.is_dir() and info.filename.startswith(prefix + "/")
    )
    return prefix, count


def _aurora_safe_member(name: str) -> bool:
    if not name or name.startswith("/") or name.startswith("\\"):
        return False
    parts = Path(name).parts
    return ".." not in parts and ":" not in parts[0]


def _aurora_analyze_sync(items: list, sector_dir: Path, payload: AuroraAnalyzePayload) -> dict:
    index = aurora_build_index(sector_dir)
    return aurora_analyze_items(
        items,
        index,
        project_dir=DATA_DIR,
        use_ai=bool(payload.use_ai),
    )


@app.get("/api/aurora/snapshots")
def api_aurora_snapshots():
    snapshots = []
    selected_id = None
    try:
        selected_id = (
            json.loads(
                (AURORA_IMPORTS_DIR / "selection.json").read_text(
                    encoding="utf-8"
                )
            ).get("selected_id")
        )
    except Exception:
        pass
    if AURORA_IMPORTS_DIR.exists():
        for manifest_path in sorted(AURORA_IMPORTS_DIR.glob("*/manifest.json")):
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            snapshots.append(_aurora_public(manifest))
    return {"ok": True, "snapshots": snapshots, "selected_id": selected_id}


@app.post("/api/aurora/import")
async def api_aurora_import(file: UploadFile = File(...)):
    guard_no_running_job("Un traitement est déjà en cours.")
    filename = file.filename or ""
    if not filename.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Fichier .zip attendu.")
    data = await file.read(AURORA_MAX_ZIP_BYTES + 1)
    if len(data) > AURORA_MAX_ZIP_BYTES:
        raise HTTPException(status_code=400, detail="Zip trop volumineux (100 Mo max).")
    digest = hashlib.sha256(data).hexdigest()
    AURORA_IMPORTS_DIR.mkdir(parents=True, exist_ok=True)

    existing = None
    for manifest_path in AURORA_IMPORTS_DIR.glob("*/manifest.json"):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if manifest.get("sha256") == digest:
            existing = manifest
            break
    if existing and (AURORA_IMPORTS_DIR / existing["snapshot_id"] / "SectorFiles").exists():
        public = _aurora_public(existing)
        public["duplicate"] = True
        return {"ok": True, "snapshot": public, "duplicate": True}

    import io
    import zipfile

    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except Exception:
        raise HTTPException(status_code=400, detail="Zip illisible.")
    if len(archive.infolist()) > AURORA_MAX_ENTRIES:
        raise HTTPException(status_code=400, detail="Trop d'entrées dans le zip.")
    total_size = sum(info.file_size for info in archive.infolist())
    if total_size > AURORA_MAX_UNCOMPRESSED_BYTES:
        raise HTTPException(status_code=400, detail="Volume décompressé trop important.")
    for info in archive.infolist():
        if not _aurora_safe_member(info.filename):
            raise HTTPException(status_code=400, detail="Chemin suspect dans le zip.")
    prefix, sector_count = _aurora_find_sector_root_in_zip(archive)
    if not prefix:
        raise HTTPException(
            status_code=400,
            detail="Dossier SectorFiles introuvable dans ce zip.",
        )

    snapshot_id = f"aurora-{digest[:12]}"
    root_dir = AURORA_IMPORTS_DIR / snapshot_id
    sector_dir = root_dir / "SectorFiles"
    if root_dir.exists():
        shutil.rmtree(root_dir)
    sector_dir.mkdir(parents=True, exist_ok=True)
    skipped = 0
    for info in archive.infolist():
        if info.is_dir() or not info.filename.startswith(prefix + "/"):
            continue
        rel = info.filename[len(prefix) + 1 :]
        if not rel:
            continue
        target = sector_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            target.write_bytes(archive.read(info))
        except Exception:
            skipped += 1

    counts: dict[str, int] = {}
    for path in sector_dir.rglob("*"):
        if path.is_file():
            ext = path.suffix.lower()
            counts[ext] = counts.get(ext, 0) + 1

    guessed = _aurora_guessed_cycle(filename)
    compatible = _aurora_current_cycle_compatible(filename)
    manifest = {
        "snapshot_id": snapshot_id,
        "zip_name": filename,
        "imported_at": now_iso(),
        "sha256": digest,
        "sector_dir": "SectorFiles",
        "entry_count": len(archive.infolist()),
        "sector_file_count": sector_count,
        "skipped": skipped,
        "counts": counts,
        "guessed_cycle": guessed,
        "cycle_compatible": compatible,
    }
    (root_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    selection_path = AURORA_IMPORTS_DIR / "selection.json"
    selection_path.write_text(
        json.dumps({"selected_id": snapshot_id}, ensure_ascii=False),
        encoding="utf-8",
    )
    return {"ok": True, "snapshot": _aurora_public(manifest), "duplicate": False}


@app.post("/api/aurora/select")
def api_aurora_select(body: AuroraSelectPayload):
    AURORA_IMPORTS_DIR.mkdir(parents=True, exist_ok=True)
    if body.snapshot_id:
        _aurora_load_manifest(body.snapshot_id)
    selection_path = AURORA_IMPORTS_DIR / "selection.json"
    selection_path.write_text(
        json.dumps({"selected_id": body.snapshot_id}, ensure_ascii=False),
        encoding="utf-8",
    )
    return {"ok": True, "selected_id": body.snapshot_id}


@app.post("/api/aurora/delete")
def api_aurora_delete(body: AuroraDeletePayload):
    directory = _aurora_snapshot_dir(body.snapshot_id)
    if not directory.exists():
        raise HTTPException(status_code=404, detail="Snapshot Aurora introuvable.")
    shutil.rmtree(directory)
    selection_path = AURORA_IMPORTS_DIR / "selection.json"
    try:
        data = json.loads(selection_path.read_text(encoding="utf-8"))
        if data.get("selected_id") == body.snapshot_id:
            selection_path.write_text(
                json.dumps({"selected_id": None}, ensure_ascii=False),
                encoding="utf-8",
            )
    except Exception:
        pass
    return {"ok": True}


@app.post("/api/aurora/analyze")
async def api_aurora_analyze(body: AuroraAnalyzePayload):
    guard_no_running_job("Un traitement est déjà en cours.")
    if not CURRENT_SESSION:
        raise HTTPException(status_code=404, detail="Aucune session active.")
    with STATE_LOCK:
        session = CURRENT_SESSION
        selected_id = None
        try:
            selected_id = json.loads(
                (AURORA_IMPORTS_DIR / "selection.json").read_text(
                    encoding="utf-8"
                )
            ).get("selected_id")
        except Exception:
            pass
        if not selected_id:
            raise HTTPException(
                status_code=400,
                detail="Aucun snapshot Aurora sélectionné.",
            )
        manifest = _aurora_load_manifest(selected_id)
        sector_dir = AURORA_IMPORTS_DIR / selected_id / "SectorFiles"
        if not sector_dir.exists():
            raise HTTPException(status_code=404, detail="Snapshot Aurora incomplet.")
        items_by_uid = {it["uid"]: it for it in session["items"]}
        if body.uids:
            items = [items_by_uid[u] for u in body.uids if u in items_by_uid]
        else:
            items = [
                it
                for it in session["items"]
                if it.get("checked") and not it.get("excluded") and not it.get("is_pagination")
            ]

    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(
        None, _aurora_analyze_sync, items, sector_dir, body
    )
    return {
        "ok": True,
        "snapshot": _aurora_public(manifest),
        "result": result,
    }


@app.post("/api/settings/ai-key/test")
def api_settings_ai_key_test(body: AiKeyPayload):
    key = body.key.strip() or None
    ok, detail = test_gemini_api_key(CONFIG_DIR, api_key=key)

    return {"ok": ok, "detail": detail}


if __name__ == "__main__":
    port = find_free_port(8000)
    url = f"http://127.0.0.1:{port}"
    print(f"\n>>> IVAO AIRAC Builder lancé sur : {url}")
    print(">>> Ferme ce terminal (ou Ctrl+C) pour arrêter l'application.\n")
    threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
