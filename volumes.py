"""Registre des volumes eAIP (France métropolitaine et outre-mer).

Chaque volume possède son propre cloisonnement : base de référence,
analyses sauvegardées (via le champ ``volume_id`` de la session), cache IA
(clés préfixées) et, en option, des fichiers de configuration en surcharge
des fichiers globaux.

Le registre est lu depuis ``volumes.json`` à la racine du projet. S'il est
absent ou invalide, les volumes par défaut ci-dessous sont utilisés — la
France métropolitaine reste toujours le volume par défaut et conserve son
dossier ``base/`` historique, pour ne rien migrer chez l'utilisateur.
"""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path


VOLUMES_FILE_NAME = "volumes.json"
DEFAULT_VOLUME_ID = "france"

VOLUME_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
OACI_PREFIX_RE = re.compile(r"^[A-Z]{2}$")

# Champs optionnels pointant vers un fichier de configuration propre au
# volume (surcharge : les entrées sont AJOUTÉES à celles du fichier global).
OVERRIDE_FILE_FIELDS = ("military_file", "chapters_file", "data_file")

DEFAULT_VOLUMES: list[dict] = [
    {
        "id": "france",
        "label": "France métropolitaine",
        "short_label": "France",
        "document_label": "FRANCE",
        "header_labels": ["AIP FRANCE", "AIRAC FRANCE"],
        "oaci_prefixes": ["LF"],
        "base_dir": "base",
        "default": True,
    },
    {
        "id": "car-sam-nam",
        "label": "CAR / SAM / NAM",
        "short_label": "CAR/SAM/NAM",
        "document_label": "CAR SAM NAM",
        "header_labels": [
            "AIP CAR SAM NAM",
            "AIRAC CAR SAM NAM",
            "AIP CAR/SAM/NAM",
        ],
        "oaci_prefixes": ["TF", "TB", "SO", "LF"],
        "base_dir": "base/car-sam-nam",
        "military_file": "aerodromes_militaires.car-sam-nam.txt",
        "chapters_file": "chapitres_exclus.car-sam-nam.txt",
        "data_file": "donnees_exclues.car-sam-nam.txt",
    },
    {
        "id": "pac-n",
        "label": "PAC N",
        "short_label": "PAC N",
        "document_label": "PAC-N",
        "header_labels": ["AIP PAC N", "AIRAC PAC-N", "AIRAC PAC N"],
        "oaci_prefixes": ["NW", "NL", "NV", "NF"],
        "base_dir": "base/pac-n",
        "military_file": "aerodromes_militaires.pac-n.txt",
        "chapters_file": "chapitres_exclus.pac-n.txt",
        "data_file": "donnees_exclues.pac-n.txt",
    },
    {
        "id": "pac-p",
        "label": "PAC P",
        "short_label": "PAC P",
        "document_label": "PAC-P",
        "header_labels": ["AIP PAC P", "AIRAC PAC-P", "AIRAC PAC P"],
        "oaci_prefixes": ["NT", "NZ", "AA"],
        "base_dir": "base/pac-p",
        "military_file": "aerodromes_militaires.pac-p.txt",
        "chapters_file": "chapitres_exclus.pac-p.txt",
        "data_file": "donnees_exclues.pac-p.txt",
    },
    {
        "id": "run",
        "label": "RUN",
        "short_label": "RUN",
        "document_label": "RUN",
        "header_labels": ["AIP RUN", "AIRAC RUN"],
        "oaci_prefixes": ["FM"],
        "base_dir": "base/run",
        "military_file": "aerodromes_militaires.run.txt",
        "chapters_file": "chapitres_exclus.run.txt",
        "data_file": "donnees_exclues.run.txt",
    },
]


def default_volumes() -> list[dict]:
    """Copie profonde des volumes par défaut."""
    return copy.deepcopy(DEFAULT_VOLUMES)


def _validate_relative_path(value: str, field: str) -> str:
    path = str(value or "").strip().replace("\\", "/")
    if not path:
        raise ValueError(f"Champ « {field} » vide.")
    if path.startswith("/") or re.match(r"^[A-Za-z]:/", path):
        raise ValueError(f"Champ « {field} » : chemin absolu interdit ({value!r}).")
    parts = [part for part in path.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise ValueError(f"Champ « {field} » : chemin invalide ({value!r}).")
    return "/".join(parts)


def validate_volumes(data) -> list[dict]:
    """Valide et normalise un registre de volumes.

    Lève ``ValueError`` avec un message explicite (affiché tel quel dans
    Paramètres). Garantit : identifiants uniques, préfixes OACI valides,
    dossiers de base distincts et confinés sous ``base/``, et conservation
    de ``base/`` pour la France (compatibilité avec les bases existantes).
    """
    if not isinstance(data, dict) or not isinstance(data.get("volumes"), list):
        raise ValueError("Format attendu : un objet JSON avec une liste « volumes ».")

    raw_volumes = data["volumes"]
    if not raw_volumes:
        raise ValueError("La liste « volumes » est vide.")

    volumes: list[dict] = []
    seen_ids: set[str] = set()
    seen_base_dirs: set[str] = set()

    for index, raw in enumerate(raw_volumes):
        where = f"Volume n°{index + 1}"
        if not isinstance(raw, dict):
            raise ValueError(f"{where} : objet JSON attendu.")

        volume_id = str(raw.get("id") or "").strip().lower()
        if not VOLUME_ID_RE.fullmatch(volume_id):
            raise ValueError(
                f"{where} : « id » invalide ({raw.get('id')!r}) — "
                "minuscules, chiffres et tirets uniquement."
            )
        if volume_id in seen_ids:
            raise ValueError(f"Volume « {volume_id} » défini deux fois.")
        seen_ids.add(volume_id)

        label = str(raw.get("label") or "").strip()
        if not label:
            raise ValueError(f"Volume « {volume_id} » : « label » manquant.")

        base_dir = _validate_relative_path(
            str(raw.get("base_dir") or ""), "base_dir"
        )
        if base_dir in seen_base_dirs:
            raise ValueError(
                f"Volume « {volume_id} » : dossier de base « {base_dir} » "
                "déjà utilisé par un autre volume."
            )
        seen_base_dirs.add(base_dir)

        if volume_id == DEFAULT_VOLUME_ID:
            if base_dir != "base":
                raise ValueError(
                    "Le volume « france » doit garder « base_dir » = « base » "
                    "(compatibilité avec la base métropolitaine existante)."
                )
        elif base_dir == "base" or not base_dir.startswith("base/"):
            raise ValueError(
                f"Volume « {volume_id} » : « base_dir » doit être de la forme "
                f"« base/{volume_id} » (cloisonnement par volume)."
            )

        prefixes_raw = raw.get("oaci_prefixes") or []
        if not isinstance(prefixes_raw, list) or not prefixes_raw:
            raise ValueError(
                f"Volume « {volume_id} » : « oaci_prefixes » doit être une "
                "liste non vide (ex. [\"LF\"])."
            )
        prefixes: list[str] = []
        for prefix in prefixes_raw:
            clean = str(prefix or "").strip().upper()
            if not OACI_PREFIX_RE.fullmatch(clean):
                raise ValueError(
                    f"Volume « {volume_id} » : préfixe OACI invalide "
                    f"({prefix!r}) — deux lettres attendues."
                )
            if clean not in prefixes:
                prefixes.append(clean)

        headers_raw = raw.get("header_labels") or []
        if not isinstance(headers_raw, list):
            raise ValueError(
                f"Volume « {volume_id} » : « header_labels » doit être une liste."
            )
        header_labels = [
            str(header).strip().upper()
            for header in headers_raw
            if str(header).strip()
        ]

        volume = {
            "id": volume_id,
            "label": label,
            "short_label": str(raw.get("short_label") or label).strip() or label,
            "document_label": (
                str(raw.get("document_label") or volume_id.upper()).strip().upper()
                or volume_id.upper()
            ),
            "header_labels": header_labels,
            "oaci_prefixes": prefixes,
            "base_dir": base_dir,
        }
        if raw.get("default"):
            volume["default"] = True

        for field in OVERRIDE_FILE_FIELDS:
            if raw.get(field):
                volume[field] = _validate_relative_path(
                    str(raw[field]), field
                )

        volumes.append(volume)

    if DEFAULT_VOLUME_ID not in seen_ids:
        raise ValueError(
            "Le volume « france » est obligatoire (il pilote la base "
            "historique « base/ »)."
        )

    defaults = [v for v in volumes if v.get("default")]
    if len(defaults) > 1:
        raise ValueError("Un seul volume peut être marqué « default ».")
    if not defaults:
        for volume in volumes:
            if volume["id"] == DEFAULT_VOLUME_ID:
                volume["default"] = True
                break

    # Le volume par défaut en premier : l'interface le proposera en tête.
    volumes.sort(key=lambda v: (0 if v.get("default") else 1, v["label"].lower()))
    return volumes


def load_volumes(project_dir: Path) -> list[dict]:
    """Lit ``volumes.json`` ; repli silencieux sur les volumes par défaut."""
    path = Path(project_dir) / VOLUMES_FILE_NAME
    if not path.exists():
        return default_volumes()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return validate_volumes(data)
    except Exception:
        return default_volumes()


def save_volumes(project_dir: Path, data) -> list[dict]:
    """Valide puis écrit ``volumes.json`` de façon atomique."""
    volumes = validate_volumes(data)
    path = Path(project_dir) / VOLUMES_FILE_NAME
    temp_path = path.with_name(path.name + ".tmp")
    temp_path.write_text(
        json.dumps({"volumes": volumes}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temp_path, path)
    return volumes


def get_volume(volumes: list[dict], volume_id: str | None) -> dict | None:
    if not volume_id:
        return None
    wanted = str(volume_id).strip().lower()
    for volume in volumes:
        if volume["id"] == wanted:
            return volume
    return None


def default_volume(volumes: list[dict]) -> dict:
    for volume in volumes:
        if volume.get("default"):
            return volume
    return get_volume(volumes, DEFAULT_VOLUME_ID) or volumes[0]


def resolve_volume(
    project_dir: Path,
    volume_id: str | None = None,
    volumes: list[dict] | None = None,
) -> dict:
    """Volume effectif : celui demandé, sinon le volume par défaut.

    Lève ``ValueError`` si l'identifiant demandé est inconnu (les couches
    HTTP traduisent en 400 ; les anciennes sessions sans volume retombent
    sur le défaut via ``volume_id_from_session``).
    """
    registry = volumes if volumes is not None else load_volumes(project_dir)
    if volume_id is None or str(volume_id).strip() == "":
        return default_volume(registry)
    volume = get_volume(registry, str(volume_id))
    if volume is None:
        known = ", ".join(v["id"] for v in registry)
        raise ValueError(
            f"Volume inconnu : {volume_id!r}. Volumes disponibles : {known}."
        )
    return volume


def public_volume(volume: dict) -> dict:
    """Vue publique d'un volume (listes déroulantes de l'interface)."""
    return {
        "id": volume["id"],
        "label": volume["label"],
        "short_label": volume.get("short_label") or volume["label"],
        "document_label": volume.get("document_label") or volume["id"].upper(),
        "oaci_prefixes": list(volume.get("oaci_prefixes") or []),
        "default": bool(volume.get("default")),
    }


def base_store_path(project_dir: Path, volume: dict) -> Path:
    """Dossier de base du volume, confiné dans le projet."""
    root = Path(project_dir).resolve()
    candidate = (root / str(volume["base_dir"])).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as err:
        raise ValueError(
            f"Dossier de base hors projet pour le volume « {volume['id']} »."
        ) from err
    return candidate


def all_oaci_prefixes(volumes: list[dict] | None = None) -> list[str]:
    """Union ordonnée des préfixes OACI de tous les volumes."""
    registry = volumes if volumes is not None else default_volumes()
    prefixes: list[str] = []
    for volume in registry:
        for prefix in volume.get("oaci_prefixes") or []:
            if prefix not in prefixes:
                prefixes.append(prefix)
    return prefixes


def oaci_prefix_pattern(prefixes: list[str] | None = None) -> str:
    """Alternance regex des préfixes (``LF|TF|…``), ``[A-Z]{2}`` si vide."""
    clean = [str(p).strip().upper() for p in (prefixes or []) if str(p).strip()]
    if not clean:
        return r"[A-Z]{2}"
    return "(?:" + "|".join(re.escape(p) for p in clean) + ")"


def volume_id_from_session(session: dict) -> str:
    """Identifiant de volume d'une session (ancien format = France)."""
    if not isinstance(session, dict):
        return DEFAULT_VOLUME_ID
    meta = session.get("meta") or {}
    raw = session.get("volume_id") or meta.get("volume_id") or ""
    return str(raw).strip().lower() or DEFAULT_VOLUME_ID


def normalize_for_detection(text: str) -> str:
    upper = str(text or "").upper()
    upper = re.sub(r"[^A-Z0-9]+", " ", upper)
    return " ".join(upper.split())


def detect_volume_id_from_text(
    text: str,
    volumes: list[dict] | None = None,
) -> str:
    """Devine le volume d'après les libellés du document (« AIP PAC N »…).

    Les volumes d'outre-mer sont testés avant la France (dont le nom de pays
    apparaît dans tous les pieds de page). Un libellé d'un mot (RUN, FRANCE)
    n'est accepté que précédé de AIP/AIRAC/eAIP, pour éviter les faux positifs.
    Renvoie ``""`` si rien de concluant n'est trouvé.
    """
    registry = volumes if volumes is not None else default_volumes()
    raw_upper = str(text or "").upper()
    normalized = " " + normalize_for_detection(raw_upper) + " "

    overseas = [v for v in registry if v["id"] != DEFAULT_VOLUME_ID]
    overseas.sort(
        key=lambda v: len(normalize_for_detection(v.get("document_label", ""))),
        reverse=True,
    )
    ordered = overseas + [
        v for v in registry if v["id"] == DEFAULT_VOLUME_ID
    ]

    for volume in ordered:
        doc_label = normalize_for_detection(volume.get("document_label", ""))
        headers = [
            normalize_for_detection(h)
            for h in (volume.get("header_labels") or [])
        ]
        candidates = [h for h in headers if h] + (
            [doc_label] if doc_label and doc_label not in headers else []
        )
        for candidate in candidates:
            if " " in candidate:
                if f" {candidate} " in normalized:
                    return volume["id"]
            elif re.search(
                r"\b(?:AIP|AIRAC|EAIP)\s+" + re.escape(candidate) + r"\b",
                raw_upper,
            ):
                return volume["id"]
    return ""
