from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import time
from typing import Callable

import pymupdf

from google import genai
from google.genai import types
from pydantic import BaseModel

from bulletin_parser import (
    build_bulletin_events,
    build_bulletin_pages,
    parse_bulletin as parse_bulletin_structured,
)
from volumes import (
    all_oaci_prefixes,
    get_volume,
    load_volumes,
    oaci_prefix_pattern,
    resolve_volume,
)


# =============================================================================
# CONSTANTES
# =============================================================================

ILLEGAL_CTRL_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]"
)

EAIP_NOISE_RE = re.compile(
    r"~~~(?:LEFT|RIGHT|END)~~~"
)

BATCH_SIZE = 35


# =============================================================================
# FICHIERS DE CONFIGURATION UTILISATEUR
# =============================================================================

DEFAULT_MILITARY_OACI = """# Liste des aérodromes militaires gérés par le département SO.
# Un code OACI par ligne.
# Une ligne commençant par # est ignorée.

# COMALAT
LFBY
LFQE
LFMC
LFQP

# ALAVIA
LFTF
LFTH
LFRJ
LFRL
LFRH

# EMAAE
LFOA
LFBC
LFBG
LFOE
LFMI
LFSX
LFBM
LFSO
LFMO
LFOJ
LFDN
LFSI
LFMY
LFKS
LFPV
"""

DEFAULT_EXCLUDED_DATA = """# Données techniques écartées automatiquement.
# Format : MOTIF | Raison affichée
#
# La comparaison ignore :
# - la casse ;
# - les accents ;
# - les espaces multiples ;
# - la ponctuation simple autour du motif.
#
# Ajoute un # au début d'une ligne pour la désactiver.

Température de référence | Température de référence (donnée administrative AD 2)
Reference temperature | Température de référence (donnée administrative AD 2)
Reference elevation | Température de référence (donnée administrative AD 2)
"""

DEFAULT_EXCLUDED_CHAPTERS = """# Chapitres AIP écartés automatiquement.
# Format : PREFIXE | Raison affichée

GEN 3 | Services / Administratif (GEN 3)
ENR 5.4 | Obstacles (ENR 5.4)
ENR 5.5 | Parachutage / Voltige / Activités (ENR 5.5)
ENR 5.6 | Faune / Rapaces (ENR 5.6)
AD 3 | Héliports (AD 3)

# Exemples optionnels :
# GEN 1 | Règlements / Adresses (GEN 1)
# ENR 1.10 | Planification des vols (ENR 1.10)
# ENR 1.11 | Adressage des plans de vol (ENR 1.11)
"""


def clean_str(text: str) -> str:
    return ILLEGAL_CTRL_RE.sub(" ", text or "")


def norm_ref(reference: str) -> str:
    normalized = " ".join(
        clean_str(reference).upper().split()
    )

    return re.sub(
        r"\s*-\s*",
        "-",
        normalized,
    )


def _registry_and_volume(
    project_dir: Path,
    volume_id: str | None = None,
    volumes: list[dict] | None = None,
) -> tuple[list[dict], dict]:
    """Registre des volumes + volume effectif pour les fichiers de config.

    Un identifiant inconnu (registre modifié depuis la création de
    l'analyse) retombe sur le volume par défaut plutôt que de planter.
    """
    project_dir = Path(project_dir)
    registry = volumes if volumes is not None else load_volumes(project_dir)
    try:
        volume = resolve_volume(project_dir, volume_id, registry)
    except ValueError:
        volume = resolve_volume(project_dir, None, registry)
    return registry, volume


def _override_config_path(
    project_dir: Path,
    volume: dict,
    field: str,
) -> Path | None:
    """Fichier de surcharge propre au volume, s'il existe sur le disque."""
    relative = volume.get(field) if isinstance(volume, dict) else None
    if not relative:
        return None
    path = Path(project_dir) / str(relative)
    return path if path.exists() else None


def load_military_oaci(
    project_dir: Path,
    volume_id: str | None = None,
    volumes: list[dict] | None = None,
) -> set[str]:
    """Codes militaires : fichier global + surcharge du volume, si présente.

    Les codes sont reconnus d'après les préfixes OACI du registre des
    volumes (LF…, TF…, NW…, FM…) : un même fichier global peut donc couvrir
    la métropole et l'outre-mer.
    """
    project_dir = Path(project_dir)
    registry, volume = _registry_and_volume(
        project_dir, volume_id, volumes
    )
    config_path = project_dir / "aerodromes_militaires.txt"

    if not config_path.exists():
        config_path.write_text(
            DEFAULT_MILITARY_OACI,
            encoding="utf-8",
        )

    paths = [config_path]
    override = _override_config_path(
        project_dir, volume, "military_file"
    )
    if override is not None:
        paths.append(override)

    code_pattern = (
        r"\b(" + oaci_prefix_pattern(all_oaci_prefixes(registry))
        + r"[A-Z]{2})\b"
    )
    codes = set()
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            clean_line = (
                line.split("#", 1)[0]
                .strip()
                .upper()
            )
            codes.update(re.findall(code_pattern, clean_line))

    return codes


def load_excluded_chapters(
    project_dir: Path,
    volume_id: str | None = None,
    volumes: list[dict] | None = None,
) -> list[tuple[str, str]]:
    """Chapitres exclus : fichier global + surcharge du volume, si présente."""
    project_dir = Path(project_dir)
    _, volume = _registry_and_volume(project_dir, volume_id, volumes)
    config_path = project_dir / "chapitres_exclus.txt"

    if not config_path.exists():
        config_path.write_text(
            DEFAULT_EXCLUDED_CHAPTERS,
            encoding="utf-8",
        )

    paths = [config_path]
    override = _override_config_path(
        project_dir, volume, "chapters_file"
    )
    if override is not None:
        paths.append(override)

    rules: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            clean_line = line.split("#", 1)[0].strip()

            if not clean_line:
                continue

            if "|" in clean_line:
                prefix, reason = [
                    part.strip()
                    for part in clean_line.split("|", 1)
                ]
            else:
                prefix = clean_line
                reason = f"Chapitre exclu ({prefix.upper()})"

            normalized_prefix = norm_ref(prefix)

            if normalized_prefix:
                rule = (
                    normalized_prefix,
                    reason
                    or f"Chapitre exclu ({normalized_prefix})",
                )
                if rule not in seen:
                    seen.add(rule)
                    rules.append(rule)

    return rules


def load_excluded_data_rules(
    project_dir: Path,
    volume_id: str | None = None,
    volumes: list[dict] | None = None,
) -> list[tuple[str, str]]:
    """
    Lit donnees_exclues.txt et le crée avec les règles par défaut
    s'il n'existe pas.

    Chaque règle correspond à un champ technique précis présent
    dans l'extrait d'une modification. Le fichier de surcharge propre
    au volume (s'il existe) complète les règles globales.
    """
    project_dir = Path(project_dir)
    _, volume = _registry_and_volume(project_dir, volume_id, volumes)
    config_path = project_dir / "donnees_exclues.txt"

    if not config_path.exists():
        config_path.write_text(
            DEFAULT_EXCLUDED_DATA,
            encoding="utf-8",
        )

    paths = [config_path]
    override = _override_config_path(project_dir, volume, "data_file")
    if override is not None:
        paths.append(override)

    rules: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            clean_line = line.split("#", 1)[0].strip()

            if not clean_line:
                continue

            if "|" in clean_line:
                pattern, reason = [
                    part.strip()
                    for part in clean_line.split("|", 1)
                ]
            else:
                pattern = clean_line
                reason = clean_line

            if pattern:
                rule = (pattern, reason or pattern)
                if rule not in seen:
                    seen.add(rule)
                    rules.append(rule)

    return rules


def matches_chapter_prefix(
    reference: str,
    prefix: str,
) -> bool:
    if not prefix:
        return False

    if reference == prefix:
        return True

    return (
        reference.startswith(prefix)
        and len(reference) > len(prefix)
        and reference[len(prefix)]
        in (".", "-", " ")
    )


# =============================================================================
# GEMINI : SCHÉMA ET CONSIGNES
# =============================================================================

class BlockAISummary(BaseModel):
    id: int
    synthese: str
    nature: str


SYSTEM_PROMPT = """
Tu es un expert en information aéronautique française
(SIA / AIP France) et opérations ATC pour IVAO France.

On te fournit des blocs extraits d'un amendement AIRAC.

Règles :

1. synthese
- Français.
- Une ou deux phrases très courtes.
- Style orienté action.
- Conserve les fréquences, identifiants, limites verticales,
  routes, points, NAVAID et codes OACI.
- Ne recopie pas les longues coordonnées.
- N'invente aucune donnée.
- Ne devine jamais une ancienne valeur.

2. nature
Exemples :
- FIX / Repère
- VOR / NDB
- Route ATS / Airway
- Zone P / R / D
- Espace ATS / Fréquence
- Données aérodrome
- Tableau DATA
- Administratif / Éditorial
"""


# =============================================================================
# DÉCODEUR DES POLICES CARTOGRAPHIQUES SIA
# =============================================================================

FALLBACK_GLYPHS = {
    "space": " ",
    "copyright": "©",
    "eacute": "é",
    "egrave": "è",
    "ecircumflex": "ê",
    "agrave": "à",
    "ccedilla": "ç",
    "slash": "/",
    "colon": ":",
    "comma": ",",
    "period": ".",
    "hyphen": "-",
    "parenleft": "(",
    "parenright": ")",
    "degree": "°",
}


def parse_mt_encoding(
    doc,
    font_xref: int,
) -> dict[int, str] | None:
    font_object = doc.xref_object(
        font_xref
    )

    encoding_match = re.search(
        r"/Encoding\s+(\d+)\s+0\s+R",
        font_object,
    )

    if encoding_match:
        encoding_object = doc.xref_object(
            int(encoding_match.group(1))
        )
    else:
        encoding_object = font_object

    differences_match = re.search(
        r"/Differences\s*\[(.*?)\]",
        encoding_object,
        re.S,
    )

    if not differences_match:
        return None

    mapping = {}
    current_code = 0
    has_mt = False

    for token in differences_match.group(1).split():
        if token.startswith("/"):
            glyph_name = token[1:]

            mt_match = re.match(
                r"^MT(\d+)$",
                glyph_name,
            )

            if mt_match:
                unicode_value = int(
                    mt_match.group(1)
                )

                if 0 < unicode_value <= 0x10FFFF:
                    mapping[current_code] = chr(
                        unicode_value
                    )
                    has_mt = True

            elif glyph_name in FALLBACK_GLYPHS:
                mapping[current_code] = (
                    FALLBACK_GLYPHS[
                        glyph_name
                    ]
                )

            current_code += 1

        else:
            try:
                current_code = int(token)
            except ValueError:
                pass

    return mapping if has_mt else None


def get_page_mt_maps(
    doc,
    page,
    mt_cache: dict,
    only_short_names=None,
) -> list[dict]:
    entries = []
    seen_xrefs = set()

    # full=False : les champs 0 (xref) et 3 (BaseFont) suffisent, et
    # l'enumeration coute nettement moins cher. Le dedoublonnage par
    # xref evite de retraiter les memes polices referencees par des
    # centaines d'objets de la page (listes GEN d'un eAIP complet :
    # des milliers d'entrees, ~2 s/page rien qu'a enumerer). Si
    # only_short_names est fourni, seuls ces noms sont parses (les
    # polices reellement presentes dans les spans a decoder).
    for font in page.get_fonts(full=False):
        xref = font[0]

        if xref in seen_xrefs:
            continue

        seen_xrefs.add(xref)

        base_font = font[3]
        short_name = base_font.split(
            "+",
            1,
        )[-1]

        if (
            only_short_names is not None
            and short_name not in only_short_names
        ):
            continue

        if xref not in mt_cache:
            mt_cache[xref] = (
                parse_mt_encoding(
                    doc,
                    xref,
                )
            )

        character_map = mt_cache[xref]

        if not character_map:
            continue

        lower_name = short_name.lower()

        entries.append(
            {
                "base": base_font,
                "short": short_name,
                "bold": (
                    "bold" in lower_name
                ),
                "italic": (
                    "obl" in lower_name
                    or "ital" in lower_name
                ),
                "map": character_map,
            }
        )

    return entries


def decode_span_text(
    text: str,
    font_name: str,
    flags: int,
    font_entries: list[dict],
) -> str:
    if not font_entries or not text:
        return text

    exact_matches = [
        entry
        for entry in font_entries
        if (
            entry["short"] == font_name
            or entry["base"] == font_name
        )
    ]

    if len(exact_matches) == 1:
        character_map = (
            exact_matches[0]["map"]
        )

        return "".join(
            character_map.get(
                ord(character),
                character,
            )
            for character in text
        )

    short_query = font_name.split(
        "+",
        1,
    )[-1]

    candidates = [
        entry
        for entry in font_entries
        if entry["short"].startswith(
            short_query
        )
    ] or font_entries

    is_bold = bool(flags & 16)
    is_italic = bool(flags & 2)

    style_matches = [
        entry
        for entry in candidates
        if (
            entry["bold"] == is_bold
            and entry["italic"] == is_italic
        )
    ]

    pool = style_matches or candidates

    def score(entry):
        character_map = entry["map"]

        decoded = "".join(
            character_map.get(
                ord(character),
                character,
            )
            for character in text
        )

        coverage = sum(
            ord(character) in character_map
            for character in text
        )

        readable = sum(
            (
                character.isalnum()
                or character
                in " .,:/-()°'©"
            )
            for character in decoded
        )

        return coverage, readable

    character_map = max(
        pool,
        key=score,
    )["map"]

    return "".join(
        character_map.get(
            ord(character),
            character,
        )
        for character in text
    )


def extract_zone_lines(
    page,
    font_entries: list[dict],
    clip=None,
) -> list[tuple[str, list[float]]]:
    raw_spans = []

    for block in page.get_text(
        "dict",
        clip=clip,
    )["blocks"]:
        if block["type"] != 0:
            continue

        for line in block["lines"]:
            for span in line["spans"]:
                text = decode_span_text(
                    span["text"],
                    span["font"],
                    span.get("flags", 0),
                    font_entries,
                )

                text = clean_str(text)

                if not text.strip():
                    continue

                x0, y0, x1, y1 = (
                    span["bbox"]
                )

                raw_spans.append(
                    (
                        y0,
                        x0,
                        x1,
                        y1,
                        text,
                    )
                )

    raw_spans.sort(
        key=lambda item: (
            item[0],
            item[1],
        )
    )

    grouped = []

    for y0, x0, x1, y1, text in raw_spans:
        if (
            not grouped
            or abs(
                y0 - grouped[-1]["y"]
            ) > 3.8
        ):
            grouped.append(
                {
                    "y": y0,
                    "spans": [
                        (
                            x0,
                            x1,
                            y0,
                            y1,
                            text,
                        )
                    ],
                }
            )
        else:
            grouped[-1]["spans"].append(
                (
                    x0,
                    x1,
                    y0,
                    y1,
                    text,
                )
            )

    output = []

    for row in grouped:
        spans = sorted(
            row["spans"],
            key=lambda item: item[0],
        )

        parts = []
        previous_x1 = None

        row_x0 = spans[0][0]
        row_x1 = spans[0][1]
        row_y0 = spans[0][2]
        row_y1 = spans[0][3]

        for x0, x1, y0, y1, text in spans:
            if (
                previous_x1 is not None
                and x0 - previous_x1
                > 1.5
                and parts
            ):
                parts.append(" ")

            parts.append(text)
            previous_x1 = x1

            row_x0 = min(row_x0, x0)
            row_x1 = max(row_x1, x1)
            row_y0 = min(row_y0, y0)
            row_y1 = max(row_y1, y1)

        line_text = " ".join(
            "".join(parts).split()
        ).strip()

        if line_text:
            output.append(
                (
                    line_text,
                    [
                        round(row_x0, 1),
                        round(row_y0, 1),
                        round(row_x1, 1),
                        round(row_y1, 1),
                    ],
                )
            )

    return output


# =============================================================================
# UTILITAIRES MÉTIER
# =============================================================================

def parse_amdt_tag(
    tag: str,
) -> tuple[int, int] | None:
    match = re.fullmatch(
        r"A-(\d{4})-(\d{1,2})",
        tag or "",
    )

    if not match:
        return None

    return (
        int(match.group(1)),
        int(match.group(2)),
    )


def is_older_amdt_tag(
    page_tag: str,
    current_tag: str,
) -> bool:
    page_cycle = parse_amdt_tag(
        page_tag
    )

    current_cycle = parse_amdt_tag(
        current_tag
    )

    if not page_cycle or not current_cycle:
        return False

    return page_cycle < current_cycle


def format_amdt_tag(tag: str) -> str:
    parsed = parse_amdt_tag(tag)

    if not parsed:
        return tag or "inconnu"

    year, cycle = parsed

    return f"{cycle:02d}/{year}"


def get_chapter(
    reference: str,
) -> str:
    normalized = norm_ref(reference)

    ad2_match = re.match(
        r"^(AD\s+2\s+[A-Z]{4})\b",
        normalized,
    )

    if ad2_match:
        return ad2_match.group(1)

    generic_match = re.match(
        r"^((?:GEN|ENR|AD)\s+"
        r"\d+(?:\.\d+)?)",
        normalized,
    )

    if generic_match:
        return generic_match.group(1)

    return (
        normalized.split()[0]
        if normalized
        else "AUTRE"
    )


CHART_KEYWORDS_RE = re.compile(
    r"\b("
    r"DATA|IAC|SID|STAR|ADC|APDC|"
    r"GMC|COM|VAC|PATC|AOC|VFR|"
    r"RWY\d*|ILS|LOC|RNP|VOR|NDB|"
    r"ARR|DEP|INI|HLDG|ATZ|RMZ|"
    r"INSTR|MVL|VPT|TMA|CTR|SIV"
    r")\b",
    re.I,
)


def is_ad2_chart_ref(
    reference: str,
) -> bool:
    normalized = norm_ref(reference)

    match = re.match(
        r"^AD\s+2\s+[A-Z]{4}\s+(.+)$",
        normalized,
    )

    if not match:
        return False

    tail = match.group(1)

    if tail.startswith((".", "-")):
        return False

    return bool(
        CHART_KEYWORDS_RE.search(tail)
    )


def clean_chg_note(
    raw_note: str,
) -> str:
    note = clean_str(raw_note)

    note = re.sub(
        r"^.*?AMDT\s+\d+/\d+"
        r"\s*CHG\s*:\s*",
        "",
        note,
        flags=re.IGNORECASE,
    )

    note = re.sub(
        r"\s*(?:\||©|SIA\s*$|DIA\s*$).*$",
        "",
        note,
    )

    return " ".join(
        note.split()
    ).strip().rstrip(".")


ROUTINE_CHG_WORDS = {
    "var",
    "variation magnétique",
    "variation magnetique",
    "magnetic variation",
    "déclinaison magnétique",
    "declinaison magnetique",
    "normalisation",
    "standardization",
    "standardisation",
}


NON_FREQ_SAFETY_RE = re.compile(
    r"\b("
    r"sid|star|hldg|msa|qfu|poste|"
    r"postes|prkg|parking|zone|piste|"
    r"rwy|suppr|ajout|créat|creat|"
    r"renomm|édition|edition|mnm|och|"
    r"oca|tkof|twy|orientation|"
    r"orientations|vpt|ina|fna|sdf|"
    r"obstacle|clôture|balisage|"
    r"diffusomètre"
    r")\b",
    re.I,
)


def classify_chg_redundancy(
    note: str,
) -> str | None:
    if not note or not note.strip():
        return None

    clauses = [
        clause.strip(" .:;()[]-")
        for clause in re.split(
            r"[,;+]|\bet\b|\band\b",
            note,
            flags=re.I,
        )
        if clause.strip(" .:;()[]-")
    ]

    if not clauses:
        return None

    has_frequency = False

    for clause in clauses:
        tokens = [
            token.strip(
                " .:;()[]-"
            ).lower()
            for token in clause.split("/")
            if token.strip(" .:;()[]-")
        ]

        if (
            tokens
            and all(
                token in ROUTINE_CHG_WORDS
                for token in tokens
            )
        ):
            continue

        if (
            re.match(
                r"^(?:freq(?:uenc"
                r"(?:e|es|y|ies))?"
                r"|fr[ée]quences?)\b",
                clause,
                re.I,
            )
            and not NON_FREQ_SAFETY_RE.search(
                clause
            )
        ):
            has_frequency = True
            continue

        return None

    return (
        "freq_report"
        if has_frequency
        else "var_norm"
    )


def get_enroute_category(
    reference: str,
) -> str:
    normalized = norm_ref(reference)

    if normalized.startswith("ENR 4.4"):
        return "FIXs"

    if normalized.startswith(
        ("GEN 2.5", "ENR 4.1")
    ):
        return "VOR / NDB"

    if normalized.startswith("ENR 3."):
        return "Airways"

    if normalized.startswith(
        (
            "ENR 5.1",
            "ENR 5.2",
            "ENR 5.3",
        )
    ):
        return "Zones P / R / D"

    if normalized.startswith(
        (
            "ENR 2.1",
            "ENR 2.2",
        )
    ):
        return "Espaces ATS"

    return "Autres"


def get_excluded_data_reason(
    item: dict,
    excluded_data_rules: list[
        tuple[str, str]
    ],
) -> str | None:
    """
    Vérifie si l'extrait contient un champ technique configuré
    comme non pertinent pour Aurora.

    La règle est volontairement prudente :
    - elle n'exclut jamais un simple mot générique ;
    - elle vise un champ ou une ligne administrative précise ;
    - elle conserve le contenu dans l'onglet Écartés, restorable
      manuellement.
    """
    searchable_parts = [
        item.get("ref_aip", ""),
        item.get("summary", ""),
        item.get("extrait_brut", ""),
    ]

    searchable_text = clean_str(
        "\n".join(
            part
            for part in searchable_parts
            if part
        )
    ).lower()

    if not searchable_text:
        return None

    for pattern, reason in (
        excluded_data_rules or []
    ):
        normalized_pattern = (
            clean_str(pattern).lower()
        )

        if (
            normalized_pattern
            and normalized_pattern
            in searchable_text
        ):
            return reason

    return None


def get_auto_exclude_reason(
    ref: str,
    scope: str,
    ad_name: str = "",
    note_chg: str = "",
    text_sample: str = "",
    is_pagination: bool = False,
    excluded_chapters: list[
        tuple[str, str]
    ] | None = None,
) -> str | None:
    normalized = norm_ref(ref)

    if is_pagination:
        return (
            "Décalage de pagination "
            "(sans marqueur)"
        )

    for prefix, reason in (
        excluded_chapters or []
    ):
        if matches_chapter_prefix(
            normalized,
            prefix,
        ):
            return reason

    if re.search(
        r"H[EÉ]LIPORT|H[EÉ]LISTATION|"
        r"H[EÉ]LISURFACE",
        (
            f"{normalized} "
            f"{ad_name} "
            f"{text_sample[:250]}"
        ),
        re.I,
    ):
        return "Héliport / Hélistation"

    if (
        scope in ("airport", "military")
        and note_chg
    ):
        redundancy = (
            classify_chg_redundancy(
                note_chg
            )
        )

        if redundancy == "var_norm":
            return (
                "VAR / Normalisation uniquement"
            )

        if (
            redundancy == "freq_report"
            and not re.search(
                r"\bCOM\b",
                normalized,
            )
        ):
            return (
                "Fréquence sur carte "
                "(déjà dans AD 2.18 / COM)"
            )

    return None


# =============================================================================
# TAGS — nature des modifications (remplace l'ancienne « importance »)
# =============================================================================

TAG_PISTE_QFU = "Piste — orientation / QFU"
TAG_PISTE_AJOUT = "Piste — ajout / suppression"
TAG_COORDO = "Coordonnées"
TAG_FREQ = "Fréquence"
TAG_NAVAID = "Aide radio (NAVAID)"
TAG_ROUTE = "Route / Airway"
TAG_ESPACE = "Espace ATS / SIV"
TAG_ZONE = "Zone P / R / D"
TAG_PROCEDURE = "Procédure (SID / STAR / IAC)"
TAG_MILITAIRE = "Militaire"
TAG_ADMIN = "Administratif / Éditorial"
TAG_A_VERIFIER = "À vérifier"

TAGS = [
    TAG_PISTE_QFU,
    TAG_PISTE_AJOUT,
    TAG_COORDO,
    TAG_FREQ,
    TAG_NAVAID,
    TAG_ROUTE,
    TAG_ESPACE,
    TAG_ZONE,
    TAG_PROCEDURE,
    TAG_MILITAIRE,
    TAG_ADMIN,
    TAG_A_VERIFIER,
]

# Couleur de base de chaque tag (étiquette) — personnalisable dans
# Paramètres, persistée dans parametres.json (clé tag_colors).
DEFAULT_TAG_COLORS = {
    TAG_PISTE_QFU: "#ea580c",
    TAG_PISTE_AJOUT: "#dc2626",
    TAG_COORDO: "#7c3aed",
    TAG_FREQ: "#2563eb",
    TAG_NAVAID: "#0d9488",
    TAG_ROUTE: "#16a34a",
    TAG_ESPACE: "#06b6d4",
    TAG_ZONE: "#db2777",
    TAG_PROCEDURE: "#c026d3",
    TAG_MILITAIRE: "#475569",
    TAG_ADMIN: "#78716c",
    TAG_A_VERIFIER: "#ca8a04",
}


def is_actionable_tag(tag: str) -> bool:
    """Un tag « à traiter » pour l'opérateur (hors admin et à vérifier)."""
    return tag not in (TAG_ADMIN, TAG_A_VERIFIER)


def _tag_text(item: dict) -> str:
    # La nature est volontairement absente : ses libellés (« Donnée carte »,
    # « Procédure »…) se matchaient eux-mêmes via les règles de texte.
    parts = [
        item.get("ref_aip", ""),
        item.get("action", ""),
        item.get("summary", ""),
        item.get("extrait_brut", ""),
        item.get("ad_name", ""),
        item.get("chapitre", ""),
        item.get("category", ""),
    ]

    return " ".join(
        str(part) for part in parts if part
    ).lower()


def _is_military_item(
    item: dict,
    military_oaci: set,
) -> bool:
    if item.get("oaci") and item["oaci"] in military_oaci:
        return True

    text = _tag_text(item)

    if re.search(
        r"\btacan\b|\bmilitair",
        text,
        re.I,
    ):
        return True

    for code in re.findall(
        r"\b[A-Z]{4}\b", text.upper()
    ):
        if code in military_oaci:
            return True

    return False


# (motif, tag) — les premiers motifs l'emportent.
TAG_TEXT_RULES = [
    (
        r"\bvor\b|\bdme\b|\bndb\b|"
        r"\bdvor\b|\bnavaid\b",
        TAG_NAVAID,
    ),
    (
        r"\bfr[eé]quence|\bfreq\b|\batis\b|"
        r"\bmhz\b|\bunicom\b|\b\d{3}[.,]\d{3}\b",
        TAG_FREQ,
    ),
    (
        r"\bcoordonn|\bcoordo|\blatitude\b|"
        r"\blongitude\b|\bARP\b",
        TAG_COORDO,
    ),
    (
        r"\bajout\w*\b[^.]{0,40}\bpistes?\b|"
        r"\bpistes?\b[^.]{0,40}\bajout\w*\b|"
        r"suppression\s+de\s+piste|"
        r"cr[ée]ation\s+de\s+piste|"
        r"nouvelle\s+piste|retrait\s+de\s+piste",
        TAG_PISTE_AJOUT,
    ),
    (
        r"\bqfu\b|\borientation\b|"
        r"\bpistes?\b|\btkof\b",
        TAG_PISTE_QFU,
    ),
    (
        r"\bsiv\b|\bctr\b|\btma\b|\bfir\b|"
        r"\brmz\b|\batz\b|"
        r"\bespace\b|\bsecteur\b",
        TAG_ESPACE,
    ),
    (
        r"\bairways?\b|\bawy\b|"
        r"\broutes?\b",
        TAG_ROUTE,
    ),
    (
        r"\bzone\s*[PRD]\b|\binterdite?\b|"
        r"\brestrict|\bdangereux\b|\bzsm\b|"
        r"\bparachutage\b|\bvoltige\b",
        TAG_ZONE,
    ),
    (
        r"\bsid\b|\bstar\b|\biac\b|"
        r"\bproc[ée]dures?\b|"
        r"\bapproche|\binna\b|\bfna\b|\bsdf\b|"
        r"\battente\b|\bhldg\b|\bmsa\b|\bmnm\b|"
        r"\boch\b",
        TAG_PROCEDURE,
    ),
    (
        r"\bpagination\b|\badministratif|"
        r"\b[ée]ditorial|\ben\s+regard\b|"
        r"\bnormalisation\b",
        TAG_ADMIN,
    ),
]

TAG_NATURE_RULES = [
    (r"piste|tkof", TAG_PISTE_QFU),
    (r"fr[eé]quence|freq", TAG_FREQ),
    (r"vor|ndb|navaid|balise", TAG_NAVAID),
    (r"zone\s*[PRD]", TAG_ZONE),
    (r"espace", TAG_ESPACE),
    (r"route\s*ats|airway", TAG_ROUTE),
    (r"fix|repère", TAG_ROUTE),
    (r"proc[ée]dures?|attente|msa|minima", TAG_PROCEDURE),
    (r"administratif|éditorial|pagination|en regard", TAG_ADMIN),
]

TAG_REF_RULES = [
    (("GEN 2.5", "ENR 4.1"), TAG_NAVAID),
    (("ENR 4.4",), TAG_ROUTE),
    (("ENR 2.1", "ENR 2.2"), TAG_ESPACE),
    (("ENR 3.",), TAG_ROUTE),
    (("ENR 5.1", "ENR 5.2", "ENR 5.3"), TAG_ZONE),
    (("AD 1.7",), TAG_ESPACE),
    (("AD 1.3",), TAG_PISTE_QFU),
    (("GEN 3.",), TAG_ADMIN),
]


def classify_tag(
    item: dict,
    military_oaci: set | None = None,
) -> str:
    """Attribue le tag (nature de la modif) — règles déterministes.

    Cascade : contexte militaire, mots-clés du texte, nature, référence
    AIP, puis « À vérifier ». Reproductible : même modif → même tag,
    que l'IA soit active ou non.
    """
    if military_oaci and _is_military_item(
        item, military_oaci
    ):
        return TAG_MILITAIRE

    text = _tag_text(item)
    ref = norm_ref(str(item.get("ref_aip", "")))
    action = str(item.get("action", "")).lower()

    # Ajout / suppression de piste (avant le reste de la famille piste).
    if re.search(
        r"\bajout|\bsuppression|\bcr[ée]ation|"
        r"\bnouvelle|\bretrait",
        action,
    ) and re.search(
        r"\bpistes?\b|ad\s*1[.]3",
        text + " " + ref.lower(),
    ):
        return TAG_PISTE_AJOUT

    for pattern, tag in TAG_TEXT_RULES:
        if re.search(pattern, text, re.I):
            return tag

    nature = str(item.get("nature", "")).lower()

    for pattern, tag in TAG_NATURE_RULES:
        if re.search(pattern, nature, re.I):
            return tag

    for prefixes, tag in TAG_REF_RULES:
        if ref.startswith(prefixes):
            return tag

    return TAG_A_VERIFIER


def classify_chart_change(
    action: str,
    note: str,
    chart_name: str,
) -> str:
    """Nature d'une modification de carte (CHG)."""
    if action == "Supprimée (NIL)":
        return (
            "Suppression de carte / procédure"
        )

    if (
        action == "Nouvelle"
        or re.search(
            r"1[èe]re\s+[ée]dition|"
            r"1st\s+edition",
            note,
            re.I,
        )
    ):
        return (
            "Nouvelle carte / procédure"
        )

    if (
        classify_chg_redundancy(note)
        == "var_norm"
    ):
        return "Routine (VAR / normalisation)"

    combined = (
        f"{note} {chart_name}".lower()
    )

    natures = []

    if re.search(
        r"\bfreq|fréquence",
        combined,
    ):
        natures.append("Fréquence")

    if re.search(
        r"\bsid\b|\bstar\b|création|"
        r"suppression|renommage|\bina\b|"
        r"\bfna\b|\bsdf\b|procédure",
        combined,
    ):
        natures.append(
            "Procédure / Repère"
        )

    if re.search(
        r"\bhldg\b|attente",
        combined,
    ):
        natures.append("Attente (HLDG)")

    if re.search(
        r"\bmsa\b",
        combined,
    ):
        natures.append("MSA")

    if re.search(
        r"\bqfu\b|orientation|\btkof\b",
        note.lower(),
    ):
        natures.append("Piste / TKOF")

    if re.search(
        r"\bpostes?\b|\bprkg\b|parking|"
        r"stationnement|\btwy\b|taxiway",
        combined,
    ):
        natures.append(
            "Sol / Stationnement"
        )

    if re.search(
        r"\bzone\b|\bctr\b|\btma\b|"
        r"\bsiv\b|\brmz\b|\batz\b|"
        r"\brso\b",
        note.lower(),
    ):
        natures.append("Espace aérien")

    if re.search(
        r"\bmnm\b|\boch\b|\boca\b",
        note.lower(),
    ):
        natures.append(
            "Minima (MNM/OCH)"
        )

    if not natures:
        natures.append(
            "Donnée carte (à préciser)"
        )

    return " + ".join(natures)


def classify_text_section(
    reference: str,
    has_markers: bool,
    status: str,
) -> str:
    """Nature d'une section de texte, d'après la référence AIP."""
    normalized = norm_ref(reference)

    if (
        status == "MODIFICATION_PAGE"
        and not has_markers
    ):
        return "Pagination probable"

    rules = [
        (
            ("GEN 2.5", "ENR 4.1"),
            "VOR / NDB (NAVAID)",
        ),
        (
            ("ENR 4.4",),
            "FIX / Point de report",
        ),
        (
            ("ENR 2.1", "ENR 2.2"),
            "Espace ATS / Fréquence",
        ),
        (
            ("ENR 3.",),
            "Route ATS / Airway",
        ),
        (
            (
                "ENR 5.1",
                "ENR 5.2",
                "ENR 5.3",
            ),
            "Zone P / R / D",
        ),
        (
            ("ENR 5.5",),
            "Parachutage / Voltige",
        ),
        (
            ("AD 2",),
            "Données aérodrome (AD 2)",
        ),
        (
            ("GEN 3.",),
            "Services / Administratif",
        ),
        (
            (
                "AD 1.3",
                "AD 1.6",
                "AD 1.7",
            ),
            "Index / Statut aérodromes",
        ),
        (
            ("ENR 5.4",),
            "Obstacles",
        ),
        (
            ("ENR 5.6",),
            "Faune / Rapaces",
        ),
    ]

    for prefixes, nature in rules:
        if normalized.startswith(prefixes):
            return nature

    return "Autre section AIP"


# =============================================================================
# IDENTIFICATION DES PAGES
# =============================================================================

TEXT_PAGE_REF_RE = re.compile(
    r"\b("
    r"(?:GEN|ENR)\s+\d+\.\d+\s*-\s*\d+"
    # Pages de liste GEN 0.2 / GEN 0.4 : en-tête sans tiret
    # (ex. « GEN 0.4 30 »). Sans cette alternative, la page n'est pas
    # reconnue comme page liste et la première référence AD 2 de son
    # texte complet la fait passer pour une page de carte.
    r"|GEN\s+0\.[24]\s+\d+"
    r"|AD\s+2\s+[A-Z]{4}\s*-\s*\d+"
    r"|AD\s+\d+(?:\.\d+)?\s*-\s*\d+"
    r")\b"
)

AD2_CHART_REF_RE = re.compile(
    r"\b(AD\s+2\s+[A-Z]{4}\s+[^\n©]+)"
)


def get_page_info(
    doc,
    page,
    mt_cache: dict,
    oaci_prefixes: list[str] | None = None,
):
    rect = page.rect

    font_entries = get_page_mt_maps(
        doc,
        page,
        mt_cache,
    )

    top_clip = pymupdf.Rect(
        0,
        0,
        rect.width,
        75,
    )

    bottom_clip = pymupdf.Rect(
        0,
        rect.height - 95,
        rect.width,
        rect.height,
    )

    if font_entries:
        top_lines = extract_zone_lines(
            page,
            font_entries,
            top_clip,
        )

        bottom_lines = extract_zone_lines(
            page,
            font_entries,
            bottom_clip,
        )

        top_text = "\n".join(
            text
            for text, _ in top_lines
        )

        bottom_text = "\n".join(
            text
            for text, _ in bottom_lines
        )

        full_text = (
            f"{top_text}\n{bottom_text}"
        ).strip()

    else:
        bottom_lines = extract_zone_lines(
            page,
            [],
            bottom_clip,
        )

        top_text = clean_str(
            page.get_text(
                "text",
                clip=top_clip,
            )
        )

        bottom_text = clean_str(
            page.get_text(
                "text",
                clip=bottom_clip,
            )
        )

        full_text = clean_str(
            page.get_text("text")
        )

    tag_match = re.search(
        r"~~~eaip-amdt~~~"
        r"(A-\d{4}-\d{2})",
        full_text,
    )

    page_tag = (
        tag_match.group(1)
        if tag_match
        else ""
    )

    top_text = EAIP_NOISE_RE.sub(
        "",
        top_text,
    )

    bottom_text = EAIP_NOISE_RE.sub(
        "",
        bottom_text,
    )

    full_text = EAIP_NOISE_RE.sub(
        "",
        full_text,
    )

    text_reference = ""

    for zone in (
        top_text,
        bottom_text,
    ):
        match = TEXT_PAGE_REF_RE.search(
            zone
        )

        if match:
            text_reference = norm_ref(
                match.group(1)
            )
            break

    chart_reference = ""

    for zone in (
        top_text,
        bottom_text,
        full_text,
    ):
        for match in AD2_CHART_REF_RE.finditer(
            zone
        ):
            candidate = norm_ref(
                match.group(1)
            )

            if is_ad2_chart_ref(candidate):
                chart_reference = candidate
                break

        if chart_reference:
            break

    has_ad2_subsection = (
        not font_entries
        and bool(
            re.search(
                r"\bAD\s+2\s+"
                r"[A-Z]{4}\.\d+\b",
                full_text,
            )
        )
    )

    is_ad2_text_page = bool(
        (
            text_reference
            and text_reference.startswith(
                "AD 2"
            )
        )
        or (
            has_ad2_subsection
            and not chart_reference
        )
    )

    oaci = ""

    for zone in (
        text_reference,
        chart_reference,
        top_text,
        bottom_text,
        full_text,
    ):
        oaci_match = re.search(
            r"\bAD\s+2\s+([A-Z]{4})\b",
            zone,
        )

        if oaci_match:
            oaci = oaci_match.group(1)
            break

    if not oaci:
        prefixes = oaci_prefixes or all_oaci_prefixes()
        all_oaci = re.findall(
            r"\b(" + oaci_prefix_pattern(prefixes) + r"[A-Z]{2})\b",
            (
                f"{top_text} "
                f"{bottom_text} "
                f"{full_text}"
            ),
        )

        if all_oaci:
            oaci = Counter(
                all_oaci
            ).most_common(1)[0][0]

    aip_reference = (
        text_reference
        or chart_reference
    )

    if (
        not aip_reference
        and is_ad2_text_page
        and oaci
    ):
        aip_reference = f"AD 2 {oaci}"

    return {
        "aip_ref": aip_reference,
        "text_ref": text_reference,
        "chart_ref": chart_reference,
        "is_ad2_text_page": (
            is_ad2_text_page
        ),
        "oaci": oaci,
        "page_tag": page_tag,
        "full_txt": full_text,
        "bot_lines": bottom_lines,
        "has_mt_fonts": bool(
            font_entries
        ),
        "page_h": round(
            rect.height,
            1,
        ),
    }


# =============================================================================
# MARQUEURS ET EXTRACTION DU CONTENU
# =============================================================================

def detect_markers(page):
    markers = []

    width = page.rect.width
    height = page.rect.height

    for block in page.get_text(
        "dict"
    )["blocks"]:
        if block["type"] != 0:
            continue

        for line in block["lines"]:
            for span in line["spans"]:
                text = span["text"]

                has_right_arrow = (
                    "→" in text
                    or (
                        "Symbol"
                        in span["font"]
                        and any(
                            ord(character)
                            in (
                                0x2192,
                                0xF0AE,
                            )
                            for character
                            in text
                        )
                    )
                )

                has_left_arrow = (
                    "←" in text
                    or (
                        "Symbol"
                        in span["font"]
                        and any(
                            ord(character)
                            in (
                                0x2190,
                                0xF0AC,
                            )
                            for character
                            in text
                        )
                    )
                )

                if has_right_arrow:
                    markers.append(
                        {
                            "rect": pymupdf.Rect(
                                span["bbox"]
                            ),
                            "kind": "Ajout (→)",
                        }
                    )

                if has_left_arrow:
                    markers.append(
                        {
                            "rect": pymupdf.Rect(
                                span["bbox"]
                            ),
                            "kind": (
                                "Suppression (←)"
                            ),
                        }
                    )

    for drawing in page.get_drawings():
        rect = drawing["rect"]

        in_margin = (
            rect.x0 <= 68
            or 290 <= rect.x0 <= 322
            or rect.x0 >= width - 65
        )

        if (
            not in_margin
            or rect.height < 4
            or rect.height > height * 0.90
        ):
            continue

        fill = drawing.get("fill")
        stroke = drawing.get("color")

        dark_fill = (
            fill is not None
            and len(fill) >= 3
            and max(fill[:3]) < 0.35
        )

        dark_stroke = (
            stroke is not None
            and len(stroke) >= 3
            and max(stroke[:3]) < 0.35
        )

        if (
            (
                0.8 <= rect.width <= 3.8
                and dark_fill
            )
            or (
                rect.width <= 1.2
                and (
                    drawing.get("width")
                    or 0
                ) >= 1
                and dark_stroke
            )
        ):
            markers.append(
                {
                    "rect": rect,
                    "kind": (
                        "Modifié (barre)"
                    ),
                }
            )

    return markers


def get_table_grid(page):
    horizontal = []
    vertical = []

    for drawing in page.get_drawings():
        rect = drawing["rect"]

        if (
            rect.height <= 1.6
            and rect.width >= 90
            and 45 < rect.y0
            < page.rect.height - 35
        ):
            horizontal.append(
                round(
                    (
                        rect.y0
                        + rect.y1
                    ) / 2,
                    1,
                )
            )

        elif (
            rect.width <= 1.3
            and rect.height >= 12
            and rect.x0 > 68
        ):
            vertical.append(
                round(
                    (
                        rect.x0
                        + rect.x1
                    ) / 2,
                    1,
                )
            )

    def cluster(values):
        output = []

        for value in sorted(values):
            if (
                not output
                or abs(
                    value - output[-1]
                ) > 3
            ):
                output.append(value)

        return output

    return (
        cluster(horizontal),
        cluster(vertical),
    )


def extract_table_blocks(
    page,
    markers,
    horizontal_rules,
    vertical_rules,
    title_context: str = "",
):
    spans = []

    for block in page.get_text(
        "dict",
        sort=True,
    )["blocks"]:
        if block["type"] != 0:
            continue

        for line in block["lines"]:
            text = clean_str(
                "".join(
                    span["text"]
                    for span in line["spans"]
                )
            ).strip()

            if (
                text
                and text not in {"←", "→"}
                and 45
                < line["bbox"][1]
                < page.rect.height - 35
            ):
                spans.append(
                    (
                        pymupdf.Rect(
                            line["bbox"]
                        ),
                        text,
                    )
                )

    row_intervals = {}

    for marker in markers:
        marker_rect = marker["rect"]

        above = [
            value
            for value in horizontal_rules
            if (
                value
                <= marker_rect.y0 + 3.5
            )
        ]

        below = [
            value
            for value in horizontal_rules
            if (
                value
                >= marker_rect.y1 - 3.5
            )
        ]

        if (
            above
            and below
            and below[0] - above[-1]
            <= 260
        ):
            y0 = above[-1]
            y1 = below[0]

        else:
            y0 = marker_rect.y0 - 3
            y1 = marker_rect.y1 + 3

        row_intervals.setdefault(
            (
                round(y0, 1),
                round(y1, 1),
            ),
            set(),
        ).add(marker["kind"])

    rows = []

    for (y0, y1), kinds in sorted(
        row_intervals.items()
    ):
        row_spans = [
            (
                rect,
                text,
            )
            for rect, text in spans
            if (
                rect.y1 > y0 + 1
                and rect.y0 < y1 - 1
            )
        ]

        if not row_spans:
            if any(
                "Suppression" in kind
                for kind in kinds
            ):
                row_text = (
                    "[Ligne supprimée ←]"
                )
            else:
                continue

        elif len(vertical_rules) >= 2:
            columns = defaultdict(list)

            for rect, text in row_spans:
                column_index = (
                    bisect_right(
                        vertical_rules,
                        (
                            rect.x0
                            + rect.x1
                        ) / 2,
                    )
                )

                columns[
                    column_index
                ].append(
                    (
                        rect.y0,
                        rect.x0,
                        text,
                    )
                )

            cells = [
                " ".join(
                    text
                    for _, _, text
                    in sorted(
                        columns[index]
                    )
                )
                for index
                in sorted(columns)
            ]

            row_text = " | ".join(
                cell
                for cell in cells
                if cell
            )

        else:
            row_spans.sort(
                key=lambda item: (
                    item[0].y0,
                    item[0].x0,
                )
            )

            row_text = " ".join(
                text
                for _, text in row_spans
            )

        rows.append(
            {
                "motif": " + ".join(
                    sorted(kinds)
                ),
                "texte": (
                    (
                        f"[{title_context}]\n"
                        if title_context
                        else ""
                    )
                    + row_text
                ),
                "bbox": [
                    50.0,
                    round(y0, 1),
                    round(
                        page.rect.width
                        - 20,
                        1,
                    ),
                    round(y1, 1),
                ],
            }
        )

    return rows


def extract_prose_blocks(
    page,
    markers,
):
    lines = []

    for block in page.get_text(
        "dict",
        sort=True,
    )["blocks"]:
        if block["type"] != 0:
            continue

        for line in block["lines"]:
            text = clean_str(
                "".join(
                    span["text"]
                    for span in line["spans"]
                    if span["text"].strip()
                    not in {"←", "→"}
                )
            ).strip()

            if (
                text
                and 45
                < line["bbox"][1]
                < page.rect.height - 35
            ):
                lines.append(
                    {
                        "bbox": pymupdf.Rect(
                            line["bbox"]
                        ),
                        "text": text,
                    }
                )

    blocks = []

    for marker in markers:
        rect = marker["rect"]

        nearby = [
            line
            for line in lines
            if (
                line["bbox"].y1
                >= rect.y0 - 5
                and line["bbox"].y0
                <= rect.y1 + 5
            )
        ]

        if nearby:
            box = pymupdf.Rect(
                nearby[0]["bbox"]
            )

            for line in nearby[1:]:
                box.include_rect(
                    line["bbox"]
                )

            text = " ".join(
                line["text"]
                for line in nearby
            )

        else:
            box = pymupdf.Rect(rect)
            text = (
                "Élément supprimé "
                "à cet emplacement"
            )

        blocks.append(
            {
                "motif": marker["kind"],
                "texte": text,
                "bbox": [
                    round(box.x0, 1),
                    round(box.y0, 1),
                    round(box.x1, 1),
                    round(box.y1, 1),
                ],
            }
        )

    return blocks


def extract_previous_cycle_page_detail(
    page,
    markers,
):
    horizontal, vertical = (
        get_table_grid(page)
    )

    if len(horizontal) >= 2:
        blocks = extract_table_blocks(
            page,
            markers,
            horizontal,
            vertical,
        )
    else:
        blocks = extract_prose_blocks(
            page,
            markers,
        )

    if not blocks:
        return "", None

    details = []
    combined_box = None

    for block in blocks:
        text = block["texte"].strip()

        if text and text not in details:
            details.append(text)

        if block.get("bbox"):
            rect = pymupdf.Rect(
                block["bbox"]
            )

            if combined_box is None:
                combined_box = rect
            else:
                combined_box.include_rect(
                    rect
                )

    bbox = (
        [
            round(combined_box.x0, 1),
            round(combined_box.y0, 1),
            round(combined_box.x1, 1),
            round(combined_box.y1, 1),
        ]
        if combined_box
        else None
    )

    return "\n".join(details), bbox


# =============================================================================
# COMPTEURS
# =============================================================================

ENROUTE_CAT_ORDER = [
    "FIXs",
    "VOR / NDB",
    "Airways",
    "Zones P / R / D",
    "Espaces ATS",
    "Autres",
]


def recompute_summaries(
    session: dict,
) -> dict:
    items = session.get(
        "items",
        [],
    )

    metadata = session.get(
        "meta",
        {},
    )

    active_enroute = [
        item
        for item in items
        if (
            not item.get("excluded")
            and item.get("scope")
            == "enroute"
        )
    ]

    active_airports = [
        item
        for item in items
        if (
            not item.get("excluded")
            and item.get("scope")
            == "airport"
        )
    ]

    active_military = [
        item
        for item in items
        if (
            not item.get("excluded")
            and item.get("scope")
            == "military"
        )
    ]

    excluded_items = [
        item
        for item in items
        if item.get("excluded")
    ]

    checked_items = [
        item
        for item in items
        if (
            not item.get("excluded")
            and item.get("checked")
        )
    ]

    airport_stats = defaultdict(
        lambda: {
            "new": 0,
            "mod": 0,
            "del": 0,
            "data": 0,
            "txt": 0,
        }
    )

    for item in active_airports:
        oaci = (
            item.get("oaci")
            or "N/A"
        )

        if item.get("category") == "Carte":
            if (
                item.get("action")
                == "Nouvelle"
            ):
                airport_stats[
                    oaci
                ]["new"] += 1
            else:
                airport_stats[
                    oaci
                ]["mod"] += 1

        elif (
            item.get("category")
            == "Tableau DATA"
        ):
            airport_stats[
                oaci
            ]["data"] += 1

        else:
            airport_stats[
                oaci
            ]["txt"] += 1

    # Les suppressions NIL restent dans l'inventaire du bulletin,
    # mais servent toujours au diagnostic des aérodromes.
    for event in session.get(
        "bulletin_events",
        [],
    ):
        if (
            event.get("status")
            == "SUPPRESSION_PAGE"
            and event.get("scope")
            == "airport"
            and event.get("oaci")
        ):
            airport_stats[
                event["oaci"]
            ]["del"] += 1

    airport_summary = []

    for oaci in sorted(
        airport_stats
    ):
        stats = airport_stats[oaci]

        if (
            stats["new"]
            and stats["del"]
        ):
            diagnostic = (
                "Refonte de procédures"
            )

        elif stats["del"]:
            diagnostic = (
                "Suppression(s) "
                "de carte(s)"
            )

        elif stats["new"]:
            diagnostic = (
                "Nouvelle(s) carte(s)"
            )

        elif (
            stats["mod"]
            or stats["data"]
        ):
            diagnostic = (
                "Mise à jour "
                "cartes / DATA"
            )

        else:
            diagnostic = (
                "Texte AD 2 uniquement"
            )

        airport_summary.append(
            {
                "oaci": oaci,
                "name": metadata.get(
                    "oaci_names",
                    {},
                ).get(oaci, ""),
                **stats,
                "diag": diagnostic,
            }
        )

    enroute_stats = {
        category: {
            "total": 0,
            "actionable": 0,
        }
        for category
        in ENROUTE_CAT_ORDER
    }

    for item in active_enroute:
        category = item.get(
            "category",
            "Autres",
        )

        if category not in enroute_stats:
            category = "Autres"

        enroute_stats[
            category
        ]["total"] += 1

        if is_actionable_tag(
            item.get("tag", "")
        ):
            enroute_stats[
                category
            ]["actionable"] += 1

    military_oacis = {
        item.get("oaci")
        for item in active_military
        if item.get("oaci")
    }

    session["kpis"] = {
        "total_pages": session.get(
            "total_pages",
            0,
        ),

        "bulletin_total": len(
            session.get(
                "bulletin_events",
                [],
            )
        ),

        "bulletin_pages_total": len(
            session.get(
                "bulletin_pages",
                [],
            )
        ),

        "enroute_total": len(
            active_enroute
        ),

        "enroute_actionable": sum(
            is_actionable_tag(
                item.get("tag", "")
            )
            for item in active_enroute
        ),

        "airports_total": len(
            active_airports
        ),

        "airports_actionable": sum(
            is_actionable_tag(
                item.get("tag", "")
            )
            for item in active_airports
        ),

        "airports_count": len(
            airport_stats
        ),

        "military_total": len(
            active_military
        ),

        "military_airports_count": len(
            military_oacis
        ),

        "checked_total": len(
            checked_items
        ),

        "excluded_total": len(
            excluded_items
        ),

        "excluded_auto": sum(
            item.get("exclude_source")
            == "auto"
            for item in excluded_items
        ),

        "excluded_manual": sum(
            item.get("exclude_source")
            == "manual"
            for item in excluded_items
        ),

        "ai_failed": sum(
            (
                not item.get("excluded")
                and item.get("scope")
                != "military"
                and item.get("ai_status")
                in (
                    "pending",
                    "failed",
                )
            )
            for item in items
        ),
    }

    session["ad_summary"] = (
        airport_summary
    )

    session["enroute_summary"] = [
        {
            "category": category,
            **enroute_stats[
                category
            ],
        }
        for category
        in ENROUTE_CAT_ORDER
        if enroute_stats[
            category
        ]["total"]
    ]

    return session


def _match_new_chart_candidate(candidates, chart_ref):
    """Candidate du bulletin correspondant à la référence de la page.

    Correspondance exacte d'abord ; sinon meilleur recouvrement de
    jetons, à condition qu'il soit unique et que le premier jeton
    (type de carte : DATA, IAC…) de la candidate soit présent dans la
    référence de la page. Jamais la première candidate libre :
    cela étiquetait une page avec la mauvaise carte (ex. une page de
    liste GEN 0.4 étiquetée « DATA RWY07 RNP Y CODE ») et consommait
    la candidate pour la vraie page.
    """
    if not candidates or not chart_ref:
        return None

    target = norm_ref(chart_ref)

    for candidate in candidates:
        if norm_ref(candidate["ref"]) == target:
            return candidate

    target_tokens = set(target.split())
    best = None
    best_score = 0
    tied = False

    for candidate in candidates:
        ref_tokens = norm_ref(candidate["ref"]).split()
        tokens = ref_tokens[3:] if len(ref_tokens) > 3 else ref_tokens

        if not tokens or tokens[0] not in target_tokens:
            continue

        score = sum(
            1 for token in tokens if token in target_tokens
        )

        if score > best_score:
            best, best_score, tied = candidate, score, False
        elif score == best_score and score > 0:
            tied = True

    if tied or best_score < 2:
        return None

    return best


# =============================================================================
# EXTRACTION PRINCIPALE
# =============================================================================

def extract_airac_pdf(
    pdf_path: Path,
    session_id: str,
    on_progress: Callable[
        [int, str],
        None,
    ] | None = None,
    project_dir: Path | None = None,
    volume_id: str | None = None,
) -> dict:
    def report(
        percentage: int,
        message: str,
    ):
        if on_progress:
            on_progress(
                percentage,
                message,
            )

    base_directory = Path(
        project_dir
        or Path(__file__).parent
    )

    # Volume de l'analyse (France par défaut) : configurations effectives,
    # préfixes OACI reconnus et cloisonnement découlent de ce choix.
    registry = load_volumes(base_directory)
    volume = resolve_volume(base_directory, volume_id, registry)
    volume_id = volume["id"]
    oaci_prefixes = list(
        volume.get("oaci_prefixes") or all_oaci_prefixes(registry)
    )

    military_oaci = load_military_oaci(
        base_directory, volume_id, registry
    )

    excluded_chapters = load_excluded_chapters(
        base_directory, volume_id, registry
    )

    excluded_data_rules = load_excluded_data_rules(
        base_directory, volume_id, registry
    )

    doc = pymupdf.open(pdf_path)
    total_pages = len(doc)
    mt_cache = {}

    report(
        5,
        (
            "Lecture du bulletin "
            f"({total_pages} pages)..."
        ),
    )

    metadata, bulletin = parse_bulletin_structured(
        doc,
        oaci_prefixes=oaci_prefixes,
        volumes=registry,
    )

    # Garde-fou de cloisonnement : le libellé du PDF (« AIP PAC N », …)
    # doit correspondre au volume choisi dans le menu de démarrage.
    detected_id = str(metadata.get("volume_id_detected") or "")
    if detected_id and detected_id != volume_id:
        detected_volume = get_volume(registry, detected_id)
        detected_label = (
            detected_volume["label"] if detected_volume else detected_id
        )
        doc.close()
        raise ValueError(
            f"Ce PDF est un bulletin « {detected_label} » "
            f"(cycle {metadata.get('full_cycle') or '?'}) alors que le "
            f"volume sélectionné est « {volume['label']} ». "
            "Choisis le bon volume dans le menu de démarrage, puis relance "
            "l'analyse."
        )

    metadata["volume_id"] = volume_id
    metadata["volume_label"] = volume["label"]
    metadata["volume_short_label"] = volume.get("short_label") or volume["label"]
    if metadata.get("empty_bulletin") and not bulletin:
        metadata["empty_message"] = (
            f"Aucune modification dans le BMJ "
            f"{metadata.get('full_cycle') or '?'} — "
            f"{volume['label']}. Il n'y a rien à relever pour ce cycle."
        )

    bulletin_events = (
        build_bulletin_events(
            bulletin,
            military_oaci,
        )
    )

    bulletin_pages = (
        build_bulletin_pages(
            bulletin,
            doc,
            metadata[
                "bulletin_end_page"
            ],
        )
    )

    inserted_text_refs = {}
    bulletin_charts_by_oaci = (
        defaultdict(list)
    )

    items = []
    uid_sequence = 0

    def add_item(item: dict):
        nonlocal uid_sequence

        uid_sequence += 1

        item["uid"] = (
            f"i{uid_sequence}"
        )

        item.setdefault("volume_id", volume_id)

        item.setdefault(
            "checked",
            False,
        )

        # Tag (nature de la modif) — déterministe, priorité militaire.
        item["tag_auto"] = classify_tag(
            item, military_oaci
        )
        item.setdefault("tag", item["tag_auto"])
        item.setdefault("tag_manuel", False)

        forced_reason = item.pop(
            "forced_exclude_reason",
            None,
        )

        # Déplacement automatique vers l'onglet Militaire (SO).
        if (
            item["scope"] == "airport"
            and item.get("oaci")
            in military_oaci
        ):
            item["scope"] = (
                "military"
            )

            if (
                item.get("ai_status")
                == "pending"
            ):
                item["ai_status"] = (
                    "skipped"
                )

        # Priorité 1 :
        # données techniques administratives explicitement
        # configurées dans donnees_exclues.txt.
        reason = get_excluded_data_reason(
            item,
            excluded_data_rules,
        )

        # Priorité 2 :
        # chapitres exclus et autres règles automatiques classiques.
        if not reason:
            reason = get_auto_exclude_reason(
                ref=item.get(
                    "ref_aip",
                    "",
                ),
                scope=item["scope"],
                ad_name=item.get(
                    "ad_name",
                    "",
                ),
                note_chg=(
                    item.get(
                        "summary",
                        "",
                    )
                    if item.get(
                        "category"
                    ) == "Carte"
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
                excluded_chapters=(
                    excluded_chapters
                ),
            )

        # Priorité 3 :
        # raison spécifique fournie par un traitement particulier,
        # notamment les pages en regard d'un ancien cycle.
        if not reason:
            reason = forced_reason

        item["excluded"] = bool(
            reason
        )

        item["exclude_source"] = (
            "auto"
            if reason
            else None
        )

        item["exclude_reason"] = (
            reason or ""
        )

        if (
            reason
            and item.get("ai_status")
            == "pending"
        ):
            item["ai_status"] = (
                "skipped"
            )

        items.append(item)


    # -------------------------------------------------------------------------
    # INDEX DU BULLETIN POUR LE MOTEUR
    # -------------------------------------------------------------------------

    for entry in bulletin:
        reference = entry["ref"]

        if reference.startswith(
            (
                "GEN 0.2",
                "GEN 0.4",
            )
        ):
            continue

        # Une suppression NIL n'existe plus dans les pages de contenu.
        if (
            entry["statut"]
            == "SUPPRESSION_PAGE"
        ):
            continue

        inserted_reference = (
            entry.get(
                "page_inserer"
            )
            or reference
        )

        if entry["is_chart"]:
            bulletin_charts_by_oaci[
                entry["oaci"]
            ].append(
                {
                    "ref": (
                        inserted_reference
                    ),
                    "statut": (
                        entry["statut"]
                    ),
                    "used": False,
                }
            )

        else:
            inserted_text_refs[
                inserted_reference
            ] = entry["statut"]

    if metadata["short_cycle"]:
        chg_regex = re.compile(
            rf"AMDT\s+"
            rf"{re.escape(metadata['short_cycle'])}"
            rf"\s*CHG\s*:\s*([^\n]+)",
            re.I,
        )

        amendment_regex = re.compile(
            rf"\bAMDT\s+"
            rf"{re.escape(metadata['short_cycle'])}"
            rf"\b",
            re.I,
        )

    else:
        chg_regex = re.compile(
            r"AMDT\s+\d+/\d+"
            r"\s*CHG\s*:\s*([^\n]+)",
            re.I,
        )

        amendment_regex = re.compile(
            r"\bAMDT\s+\d+/\d+\b",
            re.I,
        )

    start_index = metadata[
        "bulletin_end_page"
    ]

    content_count = max(
        1,
        total_pages - start_index,
    )

    # -------------------------------------------------------------------------
    # PAGES DE CONTENU
    # -------------------------------------------------------------------------

    for page_index in range(
        start_index,
        total_pages,
    ):
        if (
            page_index - start_index
        ) % 15 == 0:
            report(
                8 + int(
                    32
                    * (
                        page_index
                        - start_index
                    )
                    / content_count
                ),
                (
                    "Analyse des pages "
                    f"({page_index + 1}/"
                    f"{total_pages})..."
                ),
            )

        page = doc[page_index]

        info = get_page_info(
            doc,
            page,
            mt_cache,
            oaci_prefixes,
        )

        full_text = info[
            "full_txt"
        ]

        reference = info[
            "aip_ref"
        ]

        oaci = info["oaci"]

        if (
            not full_text.strip()
            or reference.startswith(
                (
                    "GEN 0.2",
                    "GEN 0.4",
                )
            )
        ):
            continue

        # Recherche du pied de page CHG.
        chg_match = None
        chg_box = None

        for line_text, line_box in info[
            "bot_lines"
        ]:
            match = chg_regex.search(
                line_text
            )

            if match:
                chg_match = match
                chg_box = line_box
                break

        if chg_match is None:
            chg_match = (
                chg_regex.search(
                    full_text
                )
            )

            if chg_match:
                chg_box = [
                    20.0,
                    round(
                        page.rect.height
                        - 65,
                        1,
                    ),
                    round(
                        page.rect.width
                        - 20,
                        1,
                    ),
                    round(
                        page.rect.height
                        - 10,
                        1,
                    ),
                ]

        current_tag = bool(
            metadata["amdt_tag"]
            and info["page_tag"]
            == metadata["amdt_tag"]
        )

        current_amendment = bool(
            amendment_regex.search(
                full_text
            )
            or (
                metadata["eff_date"]
                and metadata["eff_date"]
                in full_text
            )
        )

        # ---------------------------------------------------------------------
        # PAGE EN REGARD D'UN ANCIEN CYCLE
        # ---------------------------------------------------------------------

        announced = (
            reference
            in inserted_text_refs
        )

        if (
            not announced
            and oaci
            and info["chart_ref"]
        ):
            normalized_chart = norm_ref(
                info["chart_ref"]
            )

            announced = any(
                norm_ref(
                    candidate["ref"]
                )
                == normalized_chart
                for candidate
                in bulletin_charts_by_oaci.get(
                    oaci,
                    [],
                )
            )

        previous_cycle = (
            is_older_amdt_tag(
                info["page_tag"],
                metadata["amdt_tag"],
            )
        )

        if (
            not announced
            and not current_tag
            and previous_cycle
        ):
            markers = detect_markers(
                page
            )

            if markers:
                detail, bbox = (
                    extract_previous_cycle_page_detail(
                        page,
                        markers,
                    )
                )

                airport_page = bool(
                    (
                        reference
                        and reference.startswith(
                            "AD 2"
                        )
                    )
                    or (
                        info[
                            "is_ad2_text_page"
                        ]
                        and oaci
                    )
                )

                scope = (
                    "airport"
                    if airport_page
                    else "enroute"
                )

                category = (
                    "Texte AD 2"
                    if airport_page
                    else get_enroute_category(
                        reference
                    )
                )

                add_item(
                    {
                        "scope": scope,
                        "category": category,
                        "oaci": (
                            oaci
                            if airport_page
                            else ""
                        ),
                        "ad_name": (
                            metadata[
                                "oaci_names"
                            ].get(oaci, "")
                            if airport_page
                            else ""
                        ),
                        "chapitre": (
                            get_chapter(
                                reference
                            )
                        ),
                        "ref_aip": (
                            reference
                            or (
                                "PAGE PDF "
                                f"{page_index + 1}"
                            )
                        ),
                        "page_label": (
                            f"p.{page_index + 1}"
                        ),
                        "pdf_page_num": (
                            page_index + 1
                        ),
                        "page_h": info[
                            "page_h"
                        ],
                        "action": (
                            "Ancien marqueur"
                        ),
                        "nature": (
                            "Page en regard / "
                            "cycle précédent"
                        ),
                        "summary": (
                            detail
                            or (
                                "Ancien marqueur "
                                "détecté"
                            )
                        ),
                        "extrait_brut": (
                            "Page issue du cycle "
                            f"{format_amdt_tag(info['page_tag'])}, "
                            "incluse en page en regard "
                            f"dans {metadata['full_cycle']}.\n\n"
                            f"{detail}"
                        ),
                        "ai_status": (
                            "skipped"
                        ),
                        "is_pagination": (
                            False
                        ),
                        "bbox": bbox,
                        "sort_key": [
                            (
                                oaci
                                if airport_page
                                else ENROUTE_CAT_ORDER.index(
                                    category
                                )
                            ),
                            9,
                            page_index + 1,
                        ],
                        "forced_exclude_reason": (
                            "Page en regard "
                            "(cycle précédent)"
                        ),
                    }
                )

                continue

        # ---------------------------------------------------------------------
        # CARTE AVEC CHG
        # ---------------------------------------------------------------------

        if (
            chg_match
            and not info[
                "is_ad2_text_page"
            ]
        ):
            note = clean_chg_note(
                chg_match.group(0)
            )

            if oaci:
                candidates = [
                    candidate
                    for candidate
                    in bulletin_charts_by_oaci.get(
                        oaci,
                        [],
                    )
                    if not candidate[
                        "used"
                    ]
                ]

                matched_candidate = None

                if candidates:
                    target_reference = (
                        info["chart_ref"]
                        or full_text
                    ).upper()

                    best_score = -1
                    best_candidate = None

                    for candidate in candidates:
                        if (
                            info["chart_ref"]
                            and norm_ref(
                                candidate["ref"]
                            )
                            == norm_ref(
                                info["chart_ref"]
                            )
                        ):
                            best_candidate = (
                                candidate
                            )
                            break

                        tokens = [
                            token
                            for token
                            in candidate[
                                "ref"
                            ].split()[3:]
                            if len(token) >= 2
                        ]

                        score = sum(
                            1
                            for token in tokens
                            if token
                            in target_reference
                        )

                        if score > best_score:
                            best_score = score
                            best_candidate = (
                                candidate
                            )

                    if best_candidate:
                        matched_candidate = (
                            best_candidate
                        )

                        matched_candidate[
                            "used"
                        ] = True

                chart_reference = (
                    info["chart_ref"]
                    or (
                        matched_candidate[
                            "ref"
                        ]
                        if matched_candidate
                        else (
                            f"AD 2 "
                            f"{oaci} CARTE"
                        )
                    )
                )

                short_reference = re.sub(
                    rf"^AD\s+2\s+"
                    rf"{oaci}\s*",
                    "",
                    chart_reference,
                ).strip()

                chart_status = (
                    matched_candidate[
                        "statut"
                    ]
                    if matched_candidate
                    else (
                        "MODIFICATION_PAGE"
                    )
                )

                action = (
                    "Nouvelle"
                    if (
                        chart_status
                        == "NOUVELLE_PAGE"
                        or re.search(
                            r"1[èe]re\s+"
                            r"[ée]dition|"
                            r"1st\s+edition",
                            note,
                            re.I,
                        )
                    )
                    else "Modifiée"
                )

                nature = classify_chart_change(
                    action,
                    note,
                    short_reference,
                )

                add_item(
                    {
                        "scope": (
                            "airport"
                        ),
                        "category": (
                            "Carte"
                        ),
                        "oaci": oaci,
                        "ad_name": (
                            metadata[
                                "oaci_names"
                            ].get(
                                oaci,
                                "",
                            )
                        ),
                        "chapitre": (
                            f"AD 2 {oaci}"
                        ),
                        "ref_aip": (
                            short_reference
                        ),
                        "page_label": (
                            f"p.{page_index + 1}"
                        ),
                        "pdf_page_num": (
                            page_index + 1
                        ),
                        "page_h": info[
                            "page_h"
                        ],
                        "action": action,
                        "nature": nature,
                        "summary": note,
                        "extrait_brut": (
                            chg_match
                            .group(0)
                            .strip()
                        ),
                        "ai_status": (
                            "skipped"
                        ),
                        "is_pagination": (
                            False
                        ),
                        "bbox": chg_box,
                        "sort_key": [
                            oaci,
                            1,
                            page_index + 1,
                        ],
                    }
                )

            continue

        # ---------------------------------------------------------------------
        # FEUILLE DATA OU CARTE SANS CHG
        # ---------------------------------------------------------------------

        if (
            info["chart_ref"]
            and not info[
                "is_ad2_text_page"
            ]
            and oaci
        ):
            if not (
                current_amendment
                or current_tag
            ):
                continue

            markers = (
                detect_markers(page)
                if not info[
                    "has_mt_fonts"
                ]
                else []
            )

            short_reference = re.sub(
                rf"^AD\s+2\s+"
                rf"{oaci}\s*",
                "",
                info["chart_ref"],
            ).strip()

            if markers:
                horizontal, vertical = (
                    get_table_grid(
                        page
                    )
                )

                if len(horizontal) >= 2:
                    blocks = (
                        extract_table_blocks(
                            page,
                            markers,
                            horizontal,
                            vertical,
                            info[
                                "chart_ref"
                            ],
                        )
                    )
                else:
                    blocks = (
                        extract_prose_blocks(
                            page,
                            markers,
                        )
                    )

                for block_index, block in enumerate(
                    blocks
                ):
                    add_item(
                        {
                            "scope": (
                                "airport"
                            ),
                            "category": (
                                "Tableau DATA"
                            ),
                            "oaci": oaci,
                            "ad_name": (
                                metadata[
                                    "oaci_names"
                                ].get(
                                    oaci,
                                    "",
                                )
                            ),
                            "chapitre": (
                                f"AD 2 {oaci}"
                            ),
                            "ref_aip": (
                                short_reference
                            ),
                            "page_label": (
                                f"p.{page_index + 1}"
                            ),
                            "pdf_page_num": (
                                page_index + 1
                            ),
                            "page_h": info[
                                "page_h"
                            ],
                            "action": block[
                                "motif"
                            ],
                            "nature": (
                                "Tableau DATA / "
                                "Repères"
                            ),
                            "summary": "",
                            "extrait_brut": block[
                                "texte"
                            ],
                            "ai_status": (
                                "pending"
                            ),
                            "is_pagination": (
                                False
                            ),
                            "bbox": block[
                                "bbox"
                            ],
                            "sort_key": [
                                oaci,
                                2,
                                page_index + 1,
                                block_index,
                            ],
                        }
                    )

                continue

            # Carte nouvelle sans marqueur ni note CHG.
            new_candidates = [
                candidate
                for candidate
                in bulletin_charts_by_oaci.get(
                    oaci,
                    [],
                )
                if (
                    not candidate["used"]
                    and candidate[
                        "statut"
                    ] == "NOUVELLE_PAGE"
                )
            ]

            # Appariement par la référence de la page (jamais la
            # première candidate libre) : voir
            # _match_new_chart_candidate.
            matched_new = _match_new_chart_candidate(
                new_candidates,
                info["chart_ref"],
            )

            if matched_new:
                matched_new["used"] = (
                    True
                )

                short_new = re.sub(
                    rf"^AD\s+2\s+"
                    rf"{oaci}\s*",
                    "",
                    matched_new["ref"],
                ).strip()

                add_item(
                    {
                        "scope": (
                            "airport"
                        ),
                        "category": (
                            "Carte"
                        ),
                        "oaci": oaci,
                        "ad_name": (
                            metadata[
                                "oaci_names"
                            ].get(
                                oaci,
                                "",
                            )
                        ),
                        "chapitre": (
                            f"AD 2 {oaci}"
                        ),
                        "ref_aip": (
                            short_new
                        ),
                        "page_label": (
                            f"p.{page_index + 1}"
                        ),
                        "pdf_page_num": (
                            page_index + 1
                        ),
                        "page_h": info[
                            "page_h"
                        ],
                        "action": (
                            "Nouvelle"
                        ),
                        "nature": (
                            "Nouvelle carte / "
                            "procédure"
                        ),
                        "summary": (
                            "Nouvelle carte "
                            "annoncée au bulletin"
                        ),
                        "extrait_brut": (
                            matched_new["ref"]
                        ),
                        "ai_status": (
                            "skipped"
                        ),
                        "is_pagination": (
                            False
                        ),
                        "bbox": None,
                        "sort_key": [
                            oaci,
                            1,
                            page_index + 1,
                        ],
                    }
                )

            continue

        # ---------------------------------------------------------------------
        # PAGE TEXTE NORMALE
        # ---------------------------------------------------------------------

        in_bulletin = (
            reference
            in inserted_text_refs
        )

        if (
            not in_bulletin
            and not current_tag
        ):
            continue

        page_status = (
            inserted_text_refs.get(
                reference,
                "MODIFICATION_PAGE",
            )
        )

        markers = detect_markers(
            page
        )

        airport_scope = bool(
            (
                reference
                and reference.startswith(
                    "AD 2"
                )
            )
            or (
                info[
                    "is_ad2_text_page"
                ]
                and oaci
            )
        )

        scope = (
            "airport"
            if airport_scope
            else "enroute"
        )

        category = (
            "Texte AD 2"
            if airport_scope
            else get_enroute_category(
                reference
            )
        )

        if markers:
            horizontal, vertical = (
                get_table_grid(page)
            )

            if len(horizontal) >= 2:
                blocks = (
                    extract_table_blocks(
                        page,
                        markers,
                        horizontal,
                        vertical,
                    )
                )
            else:
                blocks = (
                    extract_prose_blocks(
                        page,
                        markers,
                    )
                )

            nature = classify_text_section(
                reference,
                True,
                page_status,
            )

            for block_index, block in enumerate(
                blocks
            ):
                add_item(
                    {
                        "scope": scope,
                        "category": category,
                        "oaci": (
                            oaci
                            if airport_scope
                            else ""
                        ),
                        "ad_name": (
                            metadata[
                                "oaci_names"
                            ].get(
                                oaci,
                                "",
                            )
                            if airport_scope
                            else ""
                        ),
                        "chapitre": (
                            get_chapter(
                                reference
                            )
                        ),
                        "ref_aip": (
                            reference
                        ),
                        "page_label": (
                            f"p.{page_index + 1}"
                        ),
                        "pdf_page_num": (
                            page_index + 1
                        ),
                        "page_h": info[
                            "page_h"
                        ],
                        "action": block[
                            "motif"
                        ],
                        "nature": nature,
                        "summary": "",
                        "extrait_brut": block[
                            "texte"
                        ],
                        "ai_status": (
                            "pending"
                        ),
                        "is_pagination": (
                            False
                        ),
                        "bbox": block[
                            "bbox"
                        ],
                        "sort_key": [
                            (
                                oaci
                                if airport_scope
                                else ENROUTE_CAT_ORDER.index(
                                    category
                                )
                            ),
                            3,
                            page_index + 1,
                            block_index,
                        ],
                    }
                )

        else:
            new_page = (
                page_status
                == "NOUVELLE_PAGE"
            )

            nature = classify_text_section(
                reference,
                False,
                page_status,
            )

            add_item(
                {
                    "scope": scope,
                    "category": category,
                    "oaci": (
                        oaci
                        if airport_scope
                        else ""
                    ),
                    "ad_name": (
                        metadata[
                            "oaci_names"
                        ].get(oaci, "")
                        if airport_scope
                        else ""
                    ),
                    "chapitre": (
                        get_chapter(
                            reference
                        )
                    ),
                    "ref_aip": reference,
                    "page_label": (
                        f"p.{page_index + 1}"
                    ),
                    "pdf_page_num": (
                        page_index + 1
                    ),
                    "page_h": info[
                        "page_h"
                    ],
                    "action": (
                        "Nouvelle page"
                        if new_page
                        else (
                            "Sans marqueur"
                        )
                    ),
                    "nature": nature,
                    "summary": (
                        ""
                        if new_page
                        else (
                            "Aucun marqueur "
                            "détecté."
                        )
                    ),
                    "extrait_brut": (
                        full_text[:500]
                    ),
                    "ai_status": (
                        "pending"
                        if new_page
                        else "skipped"
                    ),
                    "is_pagination": (
                        not new_page
                    ),
                    "bbox": (
                        [
                            25.0,
                            45.0,
                            round(
                                page.rect.width
                                - 25,
                                1,
                            ),
                            round(
                                page.rect.height
                                - 35,
                                1,
                            ),
                        ]
                        if new_page
                        else None
                    ),
                    "sort_key": [
                        (
                            oaci
                            if airport_scope
                            else ENROUTE_CAT_ORDER.index(
                                category
                            )
                        ),
                        4,
                        page_index + 1,
                    ],
                }
            )

    doc.close()

    scope_order = {
        "enroute": 0,
        "airport": 1,
        "military": 2,
    }

    items.sort(
        key=lambda item: (
            scope_order.get(
                item["scope"],
                9,
            ),
            item["sort_key"],
        )
    )

    session = {
        "session_id": session_id,
        "filename": pdf_path.name,
        "pdf_path": str(pdf_path),
        "total_pages": total_pages,
        "volume_id": volume_id,
        "volume_label": volume["label"],
        "volume_short_label": (
            volume.get("short_label") or volume["label"]
        ),
        "meta": metadata,
        "items": items,

        # Inventaire détaillé utilisé par le moteur.
        "bulletin_events": (
            bulletin_events
        ),

        # Vue synthétique : une entrée par page du bulletin.
        "bulletin_pages": (
            bulletin_pages
        ),
    }

    recompute_summaries(
        session
    )

    report(
        42,
        (
            "Extraction terminée : "
            f"{len(bulletin_pages)} page(s) "
            "du bulletin, "
            f"{session['kpis']['enroute_total']} "
            "En-Route, "
            f"{session['kpis']['airports_total']} "
            "Civils."
        ),
    )

    return session


# =============================================================================
# GEMINI
# =============================================================================

def read_gemini_api_key(
    project_dir: Path,
) -> str:
    env_file = (
        project_dir / ".env"
    )

    if env_file.exists():
        for line in env_file.read_text(
            encoding="utf-8"
        ).splitlines():
            if line.startswith(
                "GEMINI_API_KEY="
            ):
                return (
                    line.split("=", 1)[1]
                    .strip()
                    .strip('"')
                    .strip("'")
                )

    return os.environ.get(
        "GEMINI_API_KEY",
        "",
    ).strip()


def test_gemini_api_key(
    project_dir: Path,
    api_key: str | None = None,
) -> tuple[bool, str]:
    """Vérifie une clé Gemini en direct (appel léger : liste des modèles).

    Renvoie (ok, message explicite). Ne modifie rien.
    """
    key = (
        api_key
        or read_gemini_api_key(project_dir)
    ).strip()

    if not key:
        return (
            False,
            "Aucune clé API configurée (fichier .env : "
            "GEMINI_API_KEY=AIza…, gratuite sur aistudio.google.com/apikey).",
        )

    try:
        client = genai.Client(api_key=key)

        for _ in client.models.list():
            break

        return (
            True,
            "Clé acceptée par Google (test en direct).",
        )
    except Exception as err:
        text = str(err)
        lowered = text.lower()

        if (
            "401" in text
            or "unauthenticated" in lowered
            or "api key not valid" in lowered
        ):
            return (
                False,
                "Clé refusée par Google (401) : "
                "elle est invalide ou révoquée.",
            )

        if (
            "429" in lowered
            or "quota" in lowered
            or "resource_exhausted" in lowered
        ):
            return (
                True,
                "Clé authentifiée, mais quota atteint (429) : "
                "elle sera utilisable plus tard.",
            )

        return (
            False,
            f"Test impossible : {text[:200]}",
        )


def list_candidate_models(
    client,
) -> list[str]:
    models = []

    try:
        for model in client.models.list():
            name = (
                model.name or ""
            ).removeprefix(
                "models/"
            )

            lower_name = (
                name.lower()
            )

            if not lower_name.startswith(
                "gemini-"
            ):
                continue

            if any(
                token in lower_name
                for token in (
                    "image",
                    "tts",
                    "audio",
                    "live",
                    "embedding",
                    "veo",
                )
            ):
                continue

            models.append(name)

    except Exception:
        pass

    return models or [
        "gemini-flash-latest",
        "gemini-2.5-flash-lite",
        "gemini-2.0-flash",
    ]


def compact_extract(
    text: str,
    max_length: int = 1400,
) -> str:
    compact = " ".join(
        text.split()
    )

    if len(compact) <= max_length:
        return compact

    return (
        f"{compact[:750]} "
        "... "
        f"{compact[-550:]}"
    )


def _session_volume_id(session: dict | None) -> str:
    """Volume d'une session (ancien format sans volume = France)."""
    if not isinstance(session, dict):
        return "france"
    meta = session.get("meta") or {}
    raw = session.get("volume_id") or meta.get("volume_id") or "france"
    return str(raw).strip().lower() or "france"


def _system_prompt_for_volume(
    project_dir: Path | None,
    volume_id: str | None,
) -> str:
    """Consigne IA adaptée au document (« AIP PAC N » plutôt que France)."""
    project_path = (
        Path(project_dir) if project_dir else Path(__file__).parent
    )
    _, volume = _registry_and_volume(project_path, volume_id)
    document_label = volume.get("document_label") or volume["label"]
    return SYSTEM_PROMPT.replace(
        "AIP France", f"AIP {document_label}"
    )


UNNAMED_SUPPRESSION_SUMMARY = (
    "Suppression — emplacement vide dans la nouvelle page "
    "(élément à identifier par comparaison à la base)"
)


def _is_unnamed_suppression(row) -> bool:
    """True si l'extrait ne nomme pas l'élément supprimé (emplacement vide).

    Les pages d'amendement présentent une suppression de ligne de
    tableau par un emplacement vide marqué ← : le nom du point
    n'existe que dans le cycle précédent. L'extraction produit alors
    le placeholder « [Ligne supprimée ←] » (éventuellement précédé du
    contexte de titre « [ENR 4.4-13] »), ou en repli prose
    « Élément supprimé à cet emplacement ». Ces lignes ne doivent
    jamais partir au IA en lot (il inventerait un nom, ex. un
    désignateur voisin pris dans le contexte du lot) ni entrer dans
    le cache IA (clé identique pour tous les points supprimés sur
    la même page : une synthèse erronée serait resservie aux cycles
    suivants — cas réel : HOMBO synthétisé « IBERU », cycle 01/2027).
    """
    extrait = str(row.get("extrait_brut") or "").strip()

    if not extrait:
        return False

    lines = [
        line.strip()
        for line in extrait.splitlines()
        if line.strip()
    ]

    if not lines:
        return False

    if lines[-1] == "Élément supprimé à cet emplacement":
        return len(lines) == 1

    return lines[-1] == "[Ligne supprimée ←]" and all(
        line.startswith("[") and line.endswith("]")
        for line in lines[:-1]
    )


def extract_surrounding_labels(page, bbox) -> dict:
    """Libellés des lignes encadrant un emplacement vide (bbox de l'item).

    Sert à nommer un élément supprimé par comparaison à la base :
    dans la nouvelle page, la ligne de première colonne (x < 110)
    immédiatement au-dessus et celle immédiatement en dessous du
    bbox. Renvoie {"avant": ..., "apres": ...} (chaînes vides si
    introuvables).
    """
    labels = {"avant": "", "apres": ""}

    if not bbox or len(bbox) != 4:
        return labels

    try:
        y0, y1 = float(bbox[1]), float(bbox[3])
    except Exception:
        return labels

    above = None
    below = None

    for block in page.get_text("dict", sort=True)["blocks"]:
        if block["type"] != 0:
            continue

        for line in block["lines"]:
            lx0, ly0, _lx1, ly1 = line["bbox"]

            if lx0 > 110 or not (
                45 < ly0 < page.rect.height - 35
            ):
                continue

            text = clean_str(
                "".join(
                    span["text"]
                    for span in line["spans"]
                    if span["text"].strip() not in {"←", "→"}
                )
            ).strip()

            if not text:
                continue

            if ly1 <= y0 + 2 and (
                above is None or ly1 > above[0]
            ):
                above = (ly1, text)

            if ly0 >= y1 - 2 and (
                below is None or ly0 < below[0]
            ):
                below = (ly0, text)

    if above:
        labels["avant"] = above[1]

    if below:
        labels["apres"] = below[1]

    return labels


def row_cache_key(
    row: dict,
    volume_id: str | None = None,
) -> str:
    """Clé de cache IA, cloisonnée par volume.

    La France conserve l'ancienne clé (aucune synthèse en cache n'est
    invalidée) ; les autres volumes préfixent la leur, car les références
    (« ENR 2.1-5 »…) existent dans chaque eAIP.
    """
    effective_volume = str(
        volume_id or row.get("volume_id") or "france"
    ).strip().lower() or "france"

    if effective_volume == "france":
        raw = (
            f"v2|"
            f"{row['ref_aip']}|"
            f"{row['action']}|"
            f"{row['extrait_brut']}"
        )
    else:
        raw = (
            f"v2|{effective_volume}|"
            f"{row['ref_aip']}|"
            f"{row['action']}|"
            f"{row['extrait_brut']}"
        )

    return hashlib.sha256(
        raw.encode("utf-8")
    ).hexdigest()[:20]


def run_ai_enrichment(
    session: dict,
    project_dir: Path,
    on_progress: Callable[
        [int, str],
        None,
    ] | None = None,
    start_pct: int = 45,
) -> dict:
    volume_id = _session_volume_id(session)
    project_path = Path(str(project_dir))
    system_prompt = _system_prompt_for_volume(project_path, volume_id)

    # Liste militaire (contexte prioritaire pour le classement des tags).
    military_oaci = load_military_oaci(project_path, volume_id)

    def report(
        percentage: int,
        message: str,
    ):
        if on_progress:
            on_progress(
                percentage,
                message,
            )

    targets = [
        item
        for item in session["items"]
        if (
            not item["excluded"]
            and item["scope"]
            != "military"
            and item["ai_status"]
            in (
                "pending",
                "failed",
            )
        )
    ]

    if not targets:
        recompute_summaries(
            session
        )

        report(
            100,
            "Aucun bloc IA à traiter.",
        )

        return session

    # Suppressions à emplacement vide : synthèse déterministe, jamais
    # envoyées au IA ni mises en cache (voir _is_unnamed_suppression).
    # Le nom de l'élément supprimé viendra de la comparaison à la base.
    named_targets = []

    for item in targets:
        if _is_unnamed_suppression(item):
            item["summary"] = UNNAMED_SUPPRESSION_SUMMARY

            if not item.get("tag_manuel"):
                item["tag_auto"] = classify_tag(
                    item, military_oaci
                )
                item["tag"] = item["tag_auto"]

            item["ai_status"] = "done"
        else:
            named_targets.append(item)

    targets = named_targets

    if not targets:
        recompute_summaries(
            session
        )

        report(
            100,
            "Suppressions sans nom dans la nouvelle page : "
            "synthèses déterministes appliquées.",
        )

        return session

    api_key = read_gemini_api_key(
        project_dir
    )

    if not api_key:
        for item in targets:
            item["ai_status"] = (
                "failed"
            )

            item["summary"] = (
                "[Clé API Gemini absente]"
            )

        recompute_summaries(
            session
        )

        report(
            100,
            "Clé Gemini absente.",
        )

        return session

    cache_path = (
        project_dir
        / "cache_ia_airac.json"
    )

    try:
        cache = (
            json.loads(
                cache_path.read_text(
                    encoding="utf-8"
                )
            )
            if cache_path.exists()
            else {}
        )
    except Exception:
        cache = {}

    pending = []

    for item in targets:
        key = row_cache_key(
            item,
            volume_id,
        )

        if key in cache:
            cached = cache[key]

            item["summary"] = (
                cached["synthese"]
            )

            item["nature"] = (
                cached.get("nature")
                or item["nature"]
            )

            if not item.get("tag_manuel"):
                item["tag_auto"] = classify_tag(
                    item, military_oaci
                )
                item["tag"] = item["tag_auto"]

            item["ai_status"] = (
                "done"
            )

        else:
            pending.append(
                (
                    key,
                    item,
                )
            )

    if not pending:
        recompute_summaries(
            session
        )

        report(
            100,
            "Résumés chargés depuis le cache.",
        )

        return session

    client = genai.Client(
        api_key=api_key
    )

    models = list_candidate_models(
        client
    )

    model_index = 0

    batches = [
        pending[
            index:index + BATCH_SIZE
        ]
        for index in range(
            0,
            len(pending),
            BATCH_SIZE,
        )
    ]

    for batch_index, batch in enumerate(
        batches
    ):
        percentage = (
            start_pct
            + int(
                (
                    98 - start_pct
                )
                * batch_index
                / max(
                    1,
                    len(batches),
                )
            )
        )

        payload = [
            {
                "id": local_id,
                "reference_aip": (
                    item["ref_aip"]
                ),
                "oaci": item["oaci"],
                "categorie": (
                    item["category"]
                ),
                "marqueur": (
                    item["action"]
                ),
                "extrait": (
                    compact_extract(
                        item[
                            "extrait_brut"
                        ]
                    )
                ),
            }
            for local_id, (
                _,
                item,
            ) in enumerate(
                batch,
                start=1,
            )
        ]

        prompt = (
            "Résume chaque bloc AIRAC :\n"
            + json.dumps(
                payload,
                ensure_ascii=False,
            )
        )

        success = False

        while model_index < len(
            models
        ):
            model = models[
                model_index
            ]

            report(
                percentage,
                (
                    f"Gemini : lot "
                    f"{batch_index + 1}/"
                    f"{len(batches)} "
                    f"({model})..."
                ),
            )

            try:
                response = (
                    client.models
                    .generate_content(
                        model=model,
                        contents=prompt,
                        config=(
                            types
                            .GenerateContentConfig(
                                system_instruction=(
                                    system_prompt
                                ),
                                temperature=0.1,
                                response_mime_type=(
                                    "application/json"
                                ),
                                response_schema=(
                                    list[
                                        BlockAISummary
                                    ]
                                ),
                            )
                        ),
                    )
                )

                results = json.loads(
                    response.text or "[]"
                )

                by_id = {
                    result["id"]: result
                    for result in results
                    if (
                        isinstance(
                            result,
                            dict,
                        )
                        and "id" in result
                    )
                }

                for local_id, (
                    key,
                    item,
                ) in enumerate(
                    batch,
                    start=1,
                ):
                    result = by_id.get(
                        local_id
                    )

                    if not result:
                        item["ai_status"] = (
                            "failed"
                        )
                        continue

                    item["summary"] = (
                        result["synthese"]
                    )

                    item["nature"] = (
                        result["nature"]
                    )

                    if not item.get(
                        "tag_manuel"
                    ):
                        item["tag_auto"] = (
                            classify_tag(
                                item, military_oaci
                            )
                        )
                        item["tag"] = item[
                            "tag_auto"
                        ]

                    item["ai_status"] = (
                        "done"
                    )

                    cache[key] = {
                        "synthese": (
                            item["summary"]
                        ),
                        "nature": (
                            item["nature"]
                        ),
                    }

                success = True
                break

            except Exception as error:
                message = str(
                    error
                ).lower()

                if any(
                    token in message
                    for token in (
                        "404",
                        "quota",
                        "429",
                        "503",
                        "unavailable",
                    )
                ):
                    model_index += 1
                    continue

                break

        if not success:
            for _, item in batch:
                item["ai_status"] = (
                    "failed"
                )

                item["summary"] = (
                    "[Erreur IA — relançable]"
                )

        cache_path.write_text(
            json.dumps(
                cache,
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        time.sleep(0.5)

    recompute_summaries(
        session
    )

    report(
        100,
        "Synthèse IA terminée.",
    )

    return session


def regenerate_item_summary(
    item: dict,
    project_dir: Path,
    volume_id: str | None = None,
) -> str:
    """Relance Gemini sur une seule ligne et renvoie une synthèse plus précise.

    Réutilise le prompt système, le schéma de réponse et la bascule de modèles
    de `run_ai_enrichment`, mais en n'attaquant qu'un seul bloc, avec le résumé
    actuel fourni comme point de comparaison.

    Ne touche ni au cache IA ni aux champs nature/tag de la ligne : seul
    le nouveau résumé est renvoyé, la persistance incombe à l'appelant.
    """
    # Suppression à emplacement vide : aucun nom à lire dans la
    # nouvelle page — ne pas laisser le IA en inventer un.
    if _is_unnamed_suppression(item):
        return UNNAMED_SUPPRESSION_SUMMARY

    effective_volume = volume_id or item.get("volume_id")
    system_prompt = _system_prompt_for_volume(
        project_dir, effective_volume
    )

    api_key = read_gemini_api_key(project_dir)

    if not api_key:
        raise RuntimeError("Clé API Gemini absente (.env).")

    client = genai.Client(api_key=api_key)

    models = list_candidate_models(client)

    payload = [
        {
            "id": 1,
            "reference_aip": item["ref_aip"],
            "oaci": item["oaci"],
            "categorie": item["category"],
            "marqueur": item["action"],
            "extrait": compact_extract(
                item["extrait_brut"]
            ),
            "resume_actuel": item.get("summary")
            or "",
        }
    ]

    prompt = (
        "Améliore la synthèse du bloc AIRAC ci-dessous.\n"
        "Réécris uniquement le champ « synthese » : "
        "plus précis et fidèle au texte de l'amendement "
        "que le résumé actuel fourni dans « resume_actuel ».\n"
        "Si « resume_actuel » est vide, produis une première synthèse.\n"
        + json.dumps(payload, ensure_ascii=False)
    )

    last_error = "Réponse IA vide ou invalide."

    for model in models:
        try:
            response = client.models.generate_content(
                model=model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=0.1,
                    response_mime_type="application/json",
                    response_schema=list[BlockAISummary],
                ),
            )

            results = json.loads(response.text or "[]")

            if (
                results
                and isinstance(results[0], dict)
                and str(results[0].get("synthese") or "").strip()
            ):
                return str(results[0]["synthese"]).strip()

            last_error = "Réponse IA vide ou invalide."
        except Exception as error:
            last_error = str(error)

            message = last_error.lower()

            if any(
                token in message
                for token in (
                    "404",
                    "quota",
                    "429",
                    "503",
                    "unavailable",
                )
            ):
                continue

            break

    raise RuntimeError(f"Échec de la relance IA : {last_error}")


# =============================================================================
# RENDU PNG
# =============================================================================

def render_page_png(
    pdf_path: Path,
    page_num: int,
    highlight_box: (
        list[float] | None
    ) = None,
    dpi: int = 155,
    doc: "pymupdf.Document | None" = None,
) -> bytes:
    """Rend une page du PDF en PNG.

    Si `doc` (document pymupdf déjà ouvert) est fourni, il est utilisé tel
    quel et laissé ouvert ; sinon le fichier est ouvert pour cet appel.
    """
    if doc is not None:
        return _render_page_png_from_doc(
            doc,
            page_num,
            highlight_box,
            dpi,
        )

    with pymupdf.open(
        pdf_path
    ) as opened_doc:
        return _render_page_png_from_doc(
            opened_doc,
            page_num,
            highlight_box,
            dpi,
        )


def _render_page_png_from_doc(
    doc,
    page_num: int,
    highlight_box: (
        list[float] | None
    ),
    dpi: int,
) -> bytes:
    page_index = max(
        0,
        min(
            page_num - 1,
            len(doc) - 1,
        ),
    )

    page = doc[page_index]

    highlighted = bool(
        highlight_box
        and len(highlight_box) == 4
    )

    if highlighted:
        # Sauvegarde des flux de contenu pour annuler le tracé ensuite :
        # le document reste ouvert et réutilisé, il ne doit pas garder la
        # marque de l'encadré pour les rendus suivants de la page.
        streams_before = [
            doc.xref_stream(xref)
            for xref in page.get_contents()
        ]

        rect = pymupdf.Rect(
            highlight_box
        )

        expanded = pymupdf.Rect(
            rect.x0 - 4,
            rect.y0 - 4,
            rect.x1 + 4,
            rect.y1 + 4,
        )

        shape = page.new_shape()

        shape.draw_rect(
            expanded
        )

        shape.finish(
            color=(
                0.88,
                0.0,
                0.45,
            ),
            fill=(
                0.95,
                0.1,
                0.55,
            ),
            fill_opacity=0.10,
            width=2.2,
        )

        shape.commit()

    pixmap = page.get_pixmap(
        dpi=dpi
    )

    if highlighted:
        # Annule le tracé de l'encadré : restauration des flux de contenu.
        for index, xref in enumerate(page.get_contents()):
            if index < len(streams_before):
                doc.update_stream(xref, streams_before[index])
            else:
                # Flux ajouté par le tracé : on le vide.
                doc.update_stream(xref, b"")

    return pixmap.tobytes(
        "png"
    )


# =============================================================================
# BASE DE RÉFÉRENCE (CYCLE PRÉCÉDENT) : MAGASIN DE PAGES ET COMPARAISON
# =============================================================================
# La base de référence est un dossier géré par l'application qui conserve,
# page par page, la dernière version connue de chaque page AIP (image JPEG +
# texte extrait), indexée par référence normalisée. Elle est alimentée par un
# import initial (gros PDF) puis par des transferts depuis les analyses
# d'amendements ; chaque écriture précise le numéro du cycle AIRAC concerné.

# Date d'en-tête (ex. « 19 FEB 2026 ») — bords assouplis : la date peut être
# collée au marqueur de cycle invisible (« 24 DEC 2026A-2026-13 »).
DATE_LINE_RE = re.compile(
    r"(\d{1,2}\s+[A-Z]{3}\s+\d{4})(?!\d)"
)

# Marqueurs de mise en page eAIP invisibles (« ~~~RIGHT~~~ », « ~~~END~~~ »,
# « ~~eaip-amdt~~~ ») : parfois collés au milieu d'une référence de page.
EAIP_MARKERS_RE = re.compile(
    r"~~~[^~]+~~~"
)

# Variantes de références de page rencontrées dans les en-têtes eAIP :
# « ENR 2.1-59 », « GEN 0.2 », « GEN 0.4 7 », « AD 1.6-7 », « AD 1.6 -5 »,
# « AD 2 LFDH.11 », « AD 2 LFDH -3 », « AD-2.LFRG-3 » (pagination bulletin).
# Motif borné : la référence seule, sans absorber une date éventuelle collée.
BASE_PAGE_REF_RE = re.compile(
    r"\b("
    r"(?:GEN|ENR|AIR|MET)\s+\d+\.\d+"
    r"(?:\s*[-.]?\s*\d+(?!\s+[A-Z]{3}))?"
    r"|AD\s*-\s*2\s*\.?\s*[A-Z]{4}\s*[-.]\s*\d+"
    r"|AD\s+2\s+[A-Z]{4}\s*[-.]\s*\d+"
    r"|AD\s+\d+(?:\.\d+)?\s*[-.]?\s*\d+(?!\s+[A-Z]{3})"
    r")"
)

AMDT_MARKER_RE = re.compile(
    r"~~~eaip-amdt~~~A-\d{4}-\d{2}"
)

_EN_MONTHS = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}


def normalize_cycle(
    cycle: str,
    default_year: int | None = None,
) -> tuple[str, int]:
    """Normalise un numéro de cycle saisi : « 12 », « 12/2026 », « A-2026-12 ».

    Renvoie (libellé canonique « N/AAAA », numéro de cycle) ; numéro 0 si non
    reconnu. L'année absente est complétée par default_year, puis par l'année
    courante : un seul format d'affichage partout. Le numéro sert de repère
    pour le rappel de mise à jour de la base.
    """
    raw = clean_str(cycle or "").upper()

    tag = parse_amdt_tag(raw)

    if tag:
        year, num = tag

        if 1 <= num <= 13:
            return f"{num:02d}/{year}", num

    match = re.fullmatch(
        r"(\d{1,2})(?:\s*/\s*(\d{4}))?",
        raw,
    )

    if match:
        num = int(match.group(1))
        year = match.group(2)

        if 1 <= num <= 13:
            year = year or str(
                default_year
                or datetime.now(timezone.utc).year
            )

            return f"{num:02d}/{year}", num

    return raw, 0


def format_cycle_label(
    label: str,
    at_iso: str = "",
) -> str:
    """Libellé de cycle canonique « N/AAAA » pour l'affichage.

    Complète un libellé legacy sans année (« 12 ») avec l'année de la date
    fournie (date d'opération de l'historique), puis l'année courante. Les
    libellés non numériques sont renvoyés tels quels.
    """
    match = re.fullmatch(
        r"(\d{1,2})(?:\s*/\s*(\d{4}))?",
        clean_str(label or "").strip(),
    )

    if not match:
        return label or ""

    num = match.group(1).zfill(2)
    year = match.group(2)

    if not year and at_iso:
        year_match = re.match(r"(\d{4})", str(at_iso))

        if year_match:
            year = year_match.group(1)

    if not year:
        year = str(datetime.now(timezone.utc).year)

    return f"{num}/{year}"


# Cycle 1/2026 effectif le 22 janvier 2026 ; cadence de 28 jours,
# 13 cycles par année (le cycle 13/2026 est effectif le 24 décembre 2026).
AIRAC_CYCLE_EPOCH = datetime(2026, 1, 22).date()
AIRAC_CYCLES_PER_YEAR = 13


def current_airac_cycle(
    today=None,
) -> tuple[str, int]:
    """Cycle AIRAC en cours à la date donnée (cadence de 28 jours).

    Renvoie (« N/AAAA », numéro). Comparer des cycles d'années différentes
    sur le seul numéro n'a pas de sens : utiliser (année, numéro).
    """
    if today is None:
        today = datetime.now(timezone.utc).date()

    rel = (today - AIRAC_CYCLE_EPOCH).days // 28
    index = rel + AIRAC_CYCLES_PER_YEAR

    year = 2025 + index // AIRAC_CYCLES_PER_YEAR
    num = index % AIRAC_CYCLES_PER_YEAR + 1

    return f"{num:02d}/{year}", num


def is_cycle_stale(
    base_label: str,
    base_num: int,
    today=None,
) -> bool:
    """La base est « pas à jour » si son cycle est strictement antérieur au
    cycle AIRAC en cours — être en avance (cycle mergé avant son entrée en
    vigueur) n'est jamais un retard. Un libellé sans année est replié sur
    l'année du cycle courant.
    """
    if not base_num:
        return False

    current_label, current_num = current_airac_cycle(today)

    def _year_of(label: str) -> int:
        if "/" in (label or ""):
            try:
                return int(label.split("/")[-1])
            except ValueError:
                pass
        return 0

    base_year = _year_of(base_label) or _year_of(current_label)
    current_year = _year_of(current_label)

    return (base_year, base_num) < (current_year, current_num)


def extract_page_reference(
    page,
    mt_cache: dict | None = None,
) -> dict:
    """Référence et date d'une page AIP, lues en haut à droite (blocs PyMuPDF).

    Deux formats d'en-tête sont gérés :
    - pages tableau  : « AIP FRANCE » à gauche, référence (ex. ENR 2.1-59)
      en haut à droite, date (ex. 16 APR 2026) juste en dessous ;
    - pages carte    : « AIP / FRANCE » sur deux lignes à gauche, référence
      (ex. AD 2 LFEC IAC RWY23 RNP) en haut à droite, date dessous.

    Les spans sont décodés via les tables MT de la page quand elle est
    composée en polices MT (cartes graphiques : texte brut codé,
    illisible sinon) — même traitement que get_page_info. mt_cache
    peut être partagé entre appels sur un même document.

    Renvoie {"ref", "date", "date_iso", "kind", "ok", "reason"} et ne lève
    jamais d'erreur : une page illisible renvoie ok=False avec un motif.
    """
    try:
        return _extract_page_reference_core(page, mt_cache)
    except Exception as error:
        return {
            "ref": "",
            "date": "",
            "date_iso": "",
            "kind": "",
            "ok": False,
            "reason": (
                "extraction impossible "
                f"({error.__class__.__name__})"
            ),
        }


def _scan_page_header(
    page,
    rect,
    font_entries: list[dict],
    data: dict | None = None,
) -> tuple[dict, set[str]]:
    """Scanne l'en-tete d'une page (bandeau superieur) a la recherche
    d'une reference et de sa date, les spans etant decodes selon
    `font_entries` (liste vide = texte brut).

    Extrait de _extract_page_reference_core : appelee d'abord en
    texte clair, puis — seulement si aucune reference n'est trouvee
    — avec les tables MT. Construire ces tables sur chaque page
    (comportement d'origine) coutait sur un eAIP complet ~1,9 s/page
    de parsing de polices, meme pour les pages ordinaires.

    Si `data` (dict PyMuPDF du bandeau) est fourni, il est reutilise
    sans re-interroger la page (essais MT par candidates).

    Renvoie (resultat, noms courts des polices des spans d'en-tete) :
    ces noms permettent a l'appelant de decider d'un second passage
    decode sans enumerer les polices de la page.
    """
    if data is None:
        data = page.get_text(
            "dict",
            clip=pymupdf.Rect(
                0,
                0,
                rect.width,
                min(140.0, rect.height * 0.25),
            ),
        )

    raw_lines = []
    header_fonts: set[str] = set()

    for block in data.get("blocks", []):
        for line in block.get("lines", []):
            text = clean_str(
                EAIP_MARKERS_RE.sub(
                    "",
                    "".join(
                        decode_span_text(
                            span.get("text", ""),
                            span.get("font", ""),
                            span.get("flags", 0),
                            font_entries,
                        )
                        for span in line.get("spans", [])
                    ),
                )
            )

            if line["bbox"][3] <= 52.0:
                for span in line.get("spans", []):
                    font_name = span.get("font", "")

                    if font_name:
                        header_fonts.add(
                            font_name.split("+", 1)[-1]
                        )

            if text:
                raw_lines.append(
                    (tuple(line["bbox"]), text)
                )

    raw_lines.sort(
        key=lambda entry: (
            entry[0][1],
            entry[0][0],
        )
    )

    # Fusion des segments alignés sur la même ligne de base : la
    # référence « GEN 0.4 » et son numéro de page « 7 » sont deux
    # segments collés qu'il faut relire comme « GEN 0.4 7 ».
    merged: list = []

    for bbox, text in raw_lines:
        if merged:
            prev_bbox, prev_text = merged[-1]

            if (
                abs(prev_bbox[1] - bbox[1]) < 4
                and bbox[0] - prev_bbox[2] < 14
            ):
                merged[-1] = (
                    (
                        prev_bbox[0],
                        prev_bbox[1],
                        bbox[2],
                        prev_bbox[3],
                    ),
                    f"{prev_text} {text}",
                )
                continue

        merged.append((bbox, text))

    # Bandeau d'en-tête : les lignes de contenu (tableaux du bulletin,
    # titres de section) commencent en dessous et sont exclues.
    header = [
        (bbox, text)
        for bbox, text in merged
        if bbox[3] <= 52.0
    ]

    right = [
        (bbox, text)
        for bbox, text in header
        if bbox[2] >= rect.width * 0.72
    ]

    def scan(lines, anchored: bool):
        """Meilleure référence : motif borné avant motif carte.

        Les lignes « référence seule » (en-têtes) priment sur les
        mentions de référence collées à un titre ou un texte.
        """
        best = None

        for bbox, text in lines:
            if anchored:
                match = BASE_PAGE_REF_RE.match(text) or AD2_CHART_REF_RE.match(
                    text
                )
            else:
                match = BASE_PAGE_REF_RE.search(text) or AD2_CHART_REF_RE.search(
                    text
                )

            if not match:
                continue

            candidate = (
                match,
                bbox,
                len(match.group(0)) >= len(text) * 0.6,
            )

            if candidate[2]:
                return candidate

            if best is None:
                best = candidate

        return best

    picked = None

    for lines, anchored in (
        (right, False),
        (header, True),
        (header, False),
    ):
        picked = scan(lines, anchored)

        if picked:
            break

    ref_text = ""
    ref_bbox = None
    date_text = ""

    if picked:
        ref_match, ref_bbox, _ = picked
        ref_text = ref_match.group(0)
        ref_top = ref_bbox[1]

        # La date se lit juste sous la référence (parfois collée à sa
        # ligne via le marqueur AMDT, parfois décalée à gauche).
        date_candidates = [
            (bbox, text)
            for bbox, text in header
            if bbox[1] >= ref_top - 2
            and bbox[1] <= ref_top + 50
            and DATE_LINE_RE.search(text)
        ]

        date_candidates.sort(
            key=lambda entry: (
                entry[0][2] < rect.width * 0.72,
                entry[0][1],
            )
        )

        if date_candidates:
            date_text = DATE_LINE_RE.search(
                date_candidates[0][1]
            ).group(1)

    if not ref_text:
        return {
            "ref": "",
            "date": "",
            "date_iso": "",
            "kind": "",
            "ok": False,
            "reason": (
                "référence introuvable en haut à droite"
            ),
        }, header_fonts

    normalized = norm_ref(ref_text)

    if not normalized:
        return {
            "ref": "",
            "date": "",
            "date_iso": "",
            "kind": "",
            "ok": False,
            "reason": (
                "référence illisible en haut à droite"
            ),
        }, header_fonts

    kind = (
        "chart"
        if is_ad2_chart_ref(normalized)
        else "text"
    )

    date_iso = ""

    date_match = DATE_LINE_RE.search(date_text)

    if date_match:
        day_s, month_s, year_s = date_match.group(1).split()
        month = _EN_MONTHS.get(month_s)

        if month:
            date_iso = (
                f"{int(year_s):04d}-"
                f"{month:02d}-"
                f"{int(day_s):02d}"
            )

    return {
        "ref": normalized,
        "date": (
            date_match.group(1)
            if date_match
            else date_text
        ),
        "date_iso": date_iso,
        "kind": kind,
        "ok": True,
        "reason": "",
    }, header_fonts



def _header_ref_codes(data: dict, rect) -> set[int]:
    """Codes de caracteres des spans en police Gen_ dans la zone
    reference (haut-droite du bandeau) — sert a prefiltrer les
    maps MT candidates sans enumerer toutes les combinaisons."""
    codes: set[int] = set()

    for block in data.get("blocks", []):
        for line in block.get("lines", []):
            bbox = line["bbox"]
            if bbox[3] > 52.0 or bbox[2] < rect.width * 0.72:
                continue

            for span in line.get("spans", []):
                short = span.get("font", "").split("+", 1)[-1]
                if not short.startswith("Gen_"):
                    continue
                for ch in span.get("text", ""):
                    codes.add(ord(ch))

    return codes


def _extract_page_reference_core(
    page,
    mt_cache: dict | None = None,
) -> dict:
    rect = page.rect
    data = page.get_text(
        "dict",
        clip=pymupdf.Rect(
            0,
            0,
            rect.width,
            min(140.0, rect.height * 0.25),
        ),
    )

    # Premier passage en texte clair : les pages ordinaires (majorite)
    # ont une reference lisible sans decodage — aucun parsing de
    # polices MT n'est alors necessaire.
    result, header_fonts = _scan_page_header(
        page, rect, [], data=data
    )

    if result["ok"]:
        return result

    # Second passage decode MT (cartes en polices customisees : sans
    # lui, l'en-tete ressort en texte code et aucune reference n'est
    # trouvee), engage seulement si les spans d'en-tete portent la
    # signature des polices MT (« Gen_... »). Sans ce filtre, chaque
    # page sans reference paierait l'enumeration complete des
    # polices de la page — ruineux sur un eAIP complet (milliers
    # d'entrees par page, ~2 s/page mesurees). Corpus 776 pages :
    # les 65 pages sauvées par le MT portent toutes la signature.
    if not any(name.startswith("Gen_") for name in header_fonts):
        return result

    try:
        doc = page.parent

        font_entries = (
            get_page_mt_maps(
                doc,
                page,
                mt_cache if mt_cache is not None else {},
                only_short_names=header_fonts,
            )
            if doc is not None
            else []
        )
    except Exception:
        font_entries = []

    if font_entries:
        result_mt, _ = _scan_page_header(
            page, rect, font_entries, data=data
        )

        if result_mt["ok"]:
            return result_mt

        # Repli par candidates : sur un eAIP complet, une page carte
        # (ex. LFBF ADC 01) peut declarer plus d'un millier de subsets
        # Gen_Helvetica-LT-Narrow distincts ; le score heuristique de
        # decode_span_text peut noyer la bonne map dans la masse.
        # On essaie chaque map couvrant les codes de la zone reference
        # et on garde la premiere qui produit une reference valide.
        ref_codes = _header_ref_codes(data, rect)
        candidates = (
            [
                entry
                for entry in font_entries
                if ref_codes.issubset(entry["map"])
            ]
            if ref_codes
            else font_entries
        )

        for entry in candidates:
            result_cand, _ = _scan_page_header(
                page, rect, [entry], data=data
            )
            if result_cand["ok"]:
                return result_cand

    return result


def base_category(
    reference: str,
) -> str:
    """Catégorie (dossier) d'une page à partir de sa référence : GEN, AD, ENR…"""
    match = re.match(r"[A-Z]+", (reference or "").strip().upper())
    head = match.group(0) if match else ""

    return head if head in {
        "GEN",
        "AD",
        "ENR",
        "AIR",
    } else "AUTRES"


def render_page_jpeg(
    doc,
    page_num: int,
    dpi: int = 155,
    quality: int = 80,
) -> bytes:
    """Rend une page en JPEG (stockage de la base de référence)."""
    page_index = max(
        0,
        min(
            page_num - 1,
            len(doc) - 1,
        ),
    )

    pixmap = doc[page_index].get_pixmap(
        dpi=dpi
    )

    return pixmap.tobytes(
        "jpeg",
        jpg_quality=quality,
    )


def _base_slug(
    reference: str,
) -> str:
    return re.sub(
        r"[^A-Z0-9]+",
        "-",
        reference.upper(),
    ).strip("-")


def base_ref_key(
    reference: str,
) -> str:
    """Clé d'indexage de la base à partir d'une référence de page.

    Normalise casse, espaces, tirets et points (« AD-2.LFRG-3 » et
    « AD 2 LFRG .3 » désignent la même page). La référence affichée reste
    la valeur norm_ref ; seule la clé d'index est assouplie, pour que la
    page de base et la page d'amendement se retrouvent même si les deux
    rendus orthographient la référence différemment.
    """
    return re.sub(
        r"[^A-Z0-9]+",
        "",
        norm_ref(reference or ""),
    )


# Cache mémoire de l'index de base : reparse évité entre appels tant que
# le fichier ne change pas (mtime+taille). Une copie superficielle est
# rendue pour protéger le cache des mutations des appelants (merge).
_BASE_INDEX_CACHE: dict[str, tuple[int, int, dict]] = {}


def load_base_index(
    store_dir: Path,
) -> dict:
    """Index {référence → page} de la base (cache mémoire invalidé par mtime)."""
    index_path = store_dir / "index.json"

    try:
        stat = index_path.stat()
    except Exception:
        return {}

    key = str(index_path)
    cached = _BASE_INDEX_CACHE.get(key)
    if (
        cached is not None
        and cached[0] == stat.st_mtime_ns
        and cached[1] == stat.st_size
    ):
        return dict(cached[2])

    try:
        data = json.loads(
            index_path.read_text(encoding="utf-8")
        )
    except Exception:
        return {}

    _BASE_INDEX_CACHE[key] = (stat.st_mtime_ns, stat.st_size, data)
    return dict(data)


def load_base_meta(
    store_dir: Path,
) -> dict | None:
    meta_path = store_dir / "base.json"

    try:
        return json.loads(
            meta_path.read_text(encoding="utf-8")
        )
    except Exception:
        return None


def find_base_page(
    store_dir: Path,
    reference: str,
) -> dict | None:
    """Retrouve une page de la base par référence normalisée (sinon None)."""
    return load_base_index(store_dir).get(
        base_ref_key(reference or "")
    )


# Rendu des images de la base : les cartes sont lues par l'IA et
# zoomees par l'utilisateur (155 dpi preserves) ; les pages texte
# ne servent qu'a l'apercu cote-a-cote de la comparaison, jamais
# a l'IA — 110 dpi y suffit largement (verifie visuellement) et
# divise environ par deux leur temps de rendu, tres majoritaires
# dans un eAIP complet.
BASE_RENDER_DPI_CHART = 155
BASE_RENDER_DPI_TEXT = 110


def _store_base_page(
    doc,
    page_index: int,
    index: dict,
    store_dir: Path,
    source_name: str,
    new_page_num: int | None = None,
    mt_cache: dict | None = None,
    excluded_chapters: list[tuple[str, str]] | None = None,
) -> str | None:
    """Écrit une page dans la base (JPEG + texte) et met à jour son index.

    Renvoie « added », « updated », « excluded » (chapitre exclu) ou None
    (page sans référence exploitable). En remplacement, les chemins de
    fichiers existants sont conservés (identité stable de la page dans
    la base).
    """
    page = doc[page_index]

    ref_info = extract_page_reference(page, mt_cache)

    if not ref_info["ok"]:
        return None

    reference = ref_info["ref"]

    if excluded_chapters:
        normalized_ref = norm_ref(reference)
        for prefix, _ in excluded_chapters:
            if matches_chapter_prefix(normalized_ref, prefix):
                return "excluded"

    key = base_ref_key(reference)
    existing = index.get(key)

    category = base_category(reference)

    if existing:
        page_num = existing["page_num"]
        image_rel = existing["image"]
        text_rel = existing["text"]
        status = "updated"
    else:
        page_num = (
            new_page_num
            if new_page_num is not None
            else page_index + 1
        )
        slug = _base_slug(reference)
        image_rel = (
            f"pages/{category}/"
            f"{page_num:04d}_{slug}.jpg"
        )
        text_rel = (
            f"pages/{category}/"
            f"{page_num:04d}_{slug}.txt"
        )
        status = "added"

    image_path = store_dir / image_rel
    text_path = store_dir / text_rel

    image_path.parent.mkdir(parents=True, exist_ok=True)

    image_path.write_bytes(
        render_page_jpeg(
            doc,
            page_index + 1,
            dpi=(
                BASE_RENDER_DPI_CHART
                if ref_info.get("kind") == "chart"
                else BASE_RENDER_DPI_TEXT
            ),
        )
    )

    page_text = clean_str(
        EAIP_MARKERS_RE.sub("", page.get_text("text"))
    )

    text_path.write_text(
        page_text,
        encoding="utf-8",
    )

    index[key] = {
        "page_num": page_num,
        "ref": reference,
        "date": ref_info["date"],
        "date_iso": ref_info["date_iso"],
        "kind": ref_info["kind"],
        "category": category,
        "image": image_rel,
        "text": text_rel,
        "source": source_name,
        "updated_at": datetime.now(
            timezone.utc
        ).isoformat(timespec="seconds"),
    }

    return status


def _format_eta(seconds: float) -> str:
    """Durée estimée restante lisible (« ~45 s », « ~3 min », « ~1 h 05 min »)."""
    total_seconds = max(0, int(round(seconds)))

    if total_seconds < 90:
        return f"~{total_seconds} s"

    total_minutes = int(round(total_seconds / 60))

    if total_minutes < 60:
        return f"~{total_minutes} min"

    hours, minutes = divmod(total_minutes, 60)

    return f"~{hours} h {minutes:02d} min"


def build_base_store(
    pdf_path: Path,
    store_dir: Path,
    cycle: str,
    on_progress: Callable[
        [float, str], None
    ]
    | None = None,
    source_name: str = "",
    excluded_chapters: list[tuple[str, str]] | None = None,
) -> dict:
    """Import initial : découpe tout le PDF en pages stockées dans la base.

    Remplace intégralement une base existante (index + base.json). Chaque
    page stockée comprend une image JPEG et son texte extrait, triés par
    catégorie et indexés par référence normalisée.

    Si `excluded_chapters` est fourni (format `load_excluded_chapters`),
    les pages dont la référence correspond à un chapitre exclu ne sont
    pas importées et sont comptabilisées dans `excluded`. Les pages sans
    référence exploitable sont comptabilisées dans `skipped` et listées
    dans `no_ref_pages` (numéros de pages 1-based).
    """
    cycle_label, cycle_num = normalize_cycle(cycle)

    # Construction dans un dossier temporaire puis permutation : un échec
    # en cours d'import ne doit jamais détruire la base existante.
    tmp_dir = store_dir.parent / f".{store_dir.name}.tmp"

    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)

    (tmp_dir / "pages").mkdir(parents=True, exist_ok=True)

    # Reste d'une permutation interrompue (crash entre les renommages) :
    # magasin absent -> restaurer l'ancien ; magasin présent -> déchet.
    aside_dir = store_dir.parent / f".{store_dir.name}.old"

    if aside_dir.exists():
        if store_dir.exists():
            shutil.rmtree(aside_dir, ignore_errors=True)
        else:
            aside_dir.rename(store_dir)

    index: dict = {}
    stored = 0
    excluded = 0
    skipped = 0
    no_ref_pages: list[int] = []

    doc = pymupdf.open(pdf_path)
    mt_cache: dict = {}

    try:
        total = len(doc)
        progress_samples: list[tuple[int, float]] = []

        for page_index in range(total):
            status = _store_base_page(
                doc,
                page_index,
                index,
                tmp_dir,
                source_name,
                mt_cache=mt_cache,
                excluded_chapters=excluded_chapters,
            )

            if status == "excluded":
                excluded += 1
            elif status:
                stored += 1
            else:
                skipped += 1
                no_ref_pages.append(page_index + 1)

            if on_progress and (
                page_index % 10 == 0
                or page_index == total - 1
            ):
                done_pages = page_index + 1
                pct = round(done_pages / max(total, 1) * 100, 1)
                message = (
                    "Import de la base : "
                    f"page {done_pages} / {total}"
                )

                # Estimation du temps restant sur le rythme RECENT
                # (fenetre glissante ~50 pages, affichee a partir de
                # 100 pages) : les premieres pages d'un gros PDF sont
                # atypiquement lentes (ouverture, polices) et une
                # extrapolation depuis le depart donnait des durees
                # aberrantes (« reste ~3 h » a la page 21).
                progress_samples.append(
                    (done_pages, time.monotonic())
                )

                if 100 <= done_pages < total:
                    ref_done, ref_time = progress_samples[
                        max(0, len(progress_samples) - 6)
                    ]
                    span_pages = done_pages - ref_done
                    span_time = progress_samples[-1][1] - ref_time

                    if span_pages >= 50 and span_time > 0:
                        eta = (
                            span_time
                            * (total - done_pages)
                            / span_pages
                        )
                        message += f" — reste {_format_eta(eta)}"

                on_progress(pct, message)
    finally:
        doc.close()

    now = datetime.now(timezone.utc).isoformat(
        timespec="seconds"
    )

    meta = {
        "cycle": cycle_label,
        "cycle_num": cycle_num,
        "created_at": now,
        "updated_at": now,
        "page_count": len(index),
        "excluded_count": excluded,
        "no_ref_pages": no_ref_pages,
        "source_name": source_name,
        "ops": [
            {
                "type": "import",
                "cycle": cycle_label,
                "pages": stored,
                "excluded": excluded,
                "skipped": skipped,
                "no_ref_pages": no_ref_pages,
                "at": now,
                "source": source_name,
            }
        ],
    }

    (tmp_dir / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )

    (tmp_dir / "base.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )

    if aside_dir.exists():
        shutil.rmtree(aside_dir, ignore_errors=True)

    had_old_store = store_dir.exists()

    if had_old_store:
        store_dir.rename(aside_dir)

    try:
        tmp_dir.rename(store_dir)
    except Exception:
        if (
            had_old_store
            and aside_dir.exists()
            and not store_dir.exists()
        ):
            aside_dir.rename(store_dir)

        raise

    if aside_dir.exists():
        shutil.rmtree(aside_dir, ignore_errors=True)

    return {
        "stored": stored,
        "excluded": excluded,
        "skipped": skipped,
        "no_ref_pages": no_ref_pages,
        "pages": len(index),
        "cycle": cycle_label,
        "cycle_num": cycle_num,
    }


MERGE_STAGE_NAME = ".merge_stage"


def _merge_stage_journal(
    stage: Path,
    payload: dict,
) -> None:
    """Écrit le journal de merge de façon atomique (écriture puis permutation)."""
    journal_path = stage / "journal.json"
    tmp_path = stage / "journal.json.new"

    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )

    os.replace(tmp_path, journal_path)


def _commit_merge_stage(
    store_dir: Path,
    stage: Path,
) -> None:
    """Phase de commit : pose les fichiers préparés puis permute l'index.

    Chaque fichier est posé par remplacement atomique (jamais de fichier à
    moitié écrit) ; index.json et base.json sont permutés en dernier.
    Idempotent : une interruption est reprise par recover_pending_merge.
    """
    pages_stage = stage / "pages"

    if pages_stage.exists():
        for src in sorted(pages_stage.rglob("*")):
            if not src.is_file():
                continue

            dest = (
                store_dir
                / "pages"
                / src.relative_to(pages_stage)
            )
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(src, dest)

    for name in ("index.json", "base.json"):
        src = stage / name

        if src.exists():
            os.replace(src, store_dir / name)

    shutil.rmtree(stage, ignore_errors=True)


def recover_pending_merge(
    store_dir: Path,
) -> str | None:
    """Termine ou annule un merge interrompu. Renvoie un message, sinon None.

    - journal « committing » : on termine les remplacements (roll forward) ;
    - sinon (staging) : la base vivante n'a jamais été touchée, on jette le
      staging — la base existante est strictement inchangée.
    """
    stage = store_dir / MERGE_STAGE_NAME

    if not stage.exists():
        return None

    try:
        journal = json.loads(
            (stage / "journal.json").read_text(
                encoding="utf-8"
            )
        )
    except Exception:
        journal = {}

    if journal.get("status") == "committing":
        _commit_merge_stage(store_dir, stage)

        return (
            "Un merge interrompu a été terminé "
            "automatiquement (reprise après interruption)."
        )

    shutil.rmtree(stage, ignore_errors=True)

    return (
        "Un merge interrompu avant écriture a été "
        "annulé : la base existante est inchangée."
    )


def _amdt_main_tag(doc) -> str:
    """Marqueur AMDT majoritaire du document (cycle courant du PDF)."""
    tag_counts: dict[str, int] = {}

    for page_index in range(len(doc)):
        tag_match = re.search(
            r"~~~eaip-amdt~~~(A-\d{4}-\d{2})",
            doc[page_index].get_text("text"),
        )

        if tag_match:
            tag = tag_match.group(1)
            tag_counts[tag] = tag_counts.get(tag, 0) + 1

    return max(
        tag_counts,
        key=tag_counts.get,
        default="",
    )


def preview_base_merge(
    pdf_path: Path,
    store_dir: Path,
) -> dict:
    """Compte à froid les pages du PDF qui seraient fusionnées dans la base.

    Aucune écriture. Mêmes règles que merge_pages_to_base : identité par
    base_ref_key, pages « en regard » d'un cycle antérieur exclues, pages
    sans référence lisible ignorées.
    """
    index = load_base_index(store_dir)
    known_keys = set(index.keys())

    to_add = 0
    to_update = 0
    ignored_no_ref = 0
    ignored_older_amdt = 0

    doc = pymupdf.open(pdf_path)
    mt_cache: dict = {}

    try:
        total = len(doc)
        main_tag = _amdt_main_tag(doc)

        for page_index in range(total):
            page = doc[page_index]

            tag_match = re.search(
                r"~~~eaip-amdt~~~(A-\d{4}-\d{2})",
                page.get_text("text"),
            )
            page_tag = tag_match.group(1) if tag_match else ""

            if (
                main_tag
                and page_tag
                and is_older_amdt_tag(page_tag, main_tag)
            ):
                ignored_older_amdt += 1
                continue

            ref_info = extract_page_reference(page, mt_cache)

            if not ref_info["ok"]:
                ignored_no_ref += 1
                continue

            key = base_ref_key(ref_info["ref"])

            if key in known_keys:
                to_update += 1
            else:
                to_add += 1
                known_keys.add(key)
    finally:
        doc.close()

    return {
        "total": total,
        "to_add": to_add,
        "to_update": to_update,
        "ignored_no_ref": ignored_no_ref,
        "ignored_older_amdt": ignored_older_amdt,
    }


def merge_pages_to_base(
    pdf_path: Path,
    store_dir: Path,
    cycle: str,
    on_progress: Callable[
        [int, str], None
    ]
    | None = None,
    source_name: str = "",
    op_type: str = "merge",
) -> dict:
    """Merge : fusionne TOUTES les pages d'un amendement dans la base, en un bloc.

    Identité d'une page : base_ref_key de sa référence de page (même clé =
    même page, écrasée en conservant ses chemins de fichiers ; clé absente =
    ajout). Les pages « en regard » d'un cycle antérieur et les pages sans
    référence lisible sont ignorées (comptées à part). Le cycle fourni est
    obligatoire et devient le cycle de la base.

    Exécution atomique en deux phases : préparation complète dans un dossier
    de staging (la base vivante n'est pas touchée), puis commit par
    remplacements atomiques et permutation de l'index. Toute interruption
    est reprise par recover_pending_merge sans laisser la base incohérente.
    """
    cycle_label, cycle_num = normalize_cycle(cycle)

    if not cycle_num:
        raise ValueError(
            "Numéro de cycle invalide "
            "(ex. « 12 » ou « 12/2026 »)."
        )

    recover_pending_merge(store_dir)

    store_dir.mkdir(parents=True, exist_ok=True)

    stage = store_dir / MERGE_STAGE_NAME

    if stage.exists():
        shutil.rmtree(stage)

    (stage / "pages").mkdir(parents=True)

    now = datetime.now(timezone.utc).isoformat(
        timespec="seconds"
    )

    _merge_stage_journal(
        stage,
        {
            "status": "staging",
            "cycle": cycle_label,
            "source": source_name,
            "at": now,
        },
    )

    index = load_base_index(store_dir)
    meta = load_base_meta(store_dir) or {}

    existing_nums = [
        entry.get("page_num", 0)
        for entry in index.values()
    ]
    next_num = max(existing_nums, default=0) + 1

    added = 0
    updated = 0
    skipped_no_ref = 0
    skipped_older_amdt = 0

    doc = pymupdf.open(pdf_path)
    mt_cache: dict = {}

    try:
        total = len(doc)
        main_tag = _amdt_main_tag(doc)

        for page_index in range(total):
            page = doc[page_index]

            tag_match = re.search(
                r"~~~eaip-amdt~~~(A-\d{4}-\d{2})",
                page.get_text("text"),
            )
            page_tag = tag_match.group(1) if tag_match else ""

            is_older = bool(
                main_tag
                and page_tag
                and is_older_amdt_tag(page_tag, main_tag)
            )

            status = None

            if not is_older:
                status = _store_base_page(
                    doc,
                    page_index,
                    index,
                    stage,
                    source_name,
                    new_page_num=next_num,
                    mt_cache=mt_cache,
                )

                if status == "added":
                    next_num += 1

            if status == "added":
                added += 1
            elif status == "updated":
                updated += 1
            elif is_older:
                skipped_older_amdt += 1
            else:
                skipped_no_ref += 1

            if on_progress and (
                page_index % 5 == 0
                or page_index == total - 1
            ):
                on_progress(
                    int(
                        (page_index + 1)
                        / max(total, 1)
                        * 90
                    ),
                    (
                        "Merge vers la base : "
                        f"page {page_index + 1} / {total}"
                    ),
                )
    finally:
        doc.close()

    now = datetime.now(timezone.utc).isoformat(
        timespec="seconds"
    )

    meta.setdefault("ops", [])
    meta.setdefault("created_at", now)

    meta.update(
        {
            "cycle": cycle_label,
            "cycle_num": cycle_num,
            "updated_at": now,
            "page_count": len(index),
            "source_name": source_name,
        }
    )

    meta["ops"].append(
        {
            "type": op_type,
            "cycle": cycle_label,
            "pages_added": added,
            "pages_updated": updated,
            "pages_skipped": (
                skipped_no_ref + skipped_older_amdt
            ),
            "pages_skipped_no_ref": skipped_no_ref,
            "pages_skipped_older": skipped_older_amdt,
            "at": now,
            "source": source_name,
        }
    )

    (stage / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )

    (stage / "base.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )

    _merge_stage_journal(
        stage,
        {
            "status": "committing",
            "cycle": cycle_label,
            "source": source_name,
            "at": now,
        },
    )

    if on_progress:
        on_progress(95, "Merge vers la base : écriture finale...")

    _commit_merge_stage(store_dir, stage)

    if on_progress:
        on_progress(100, "Merge terminé.")

    return {
        "added": added,
        "updated": updated,
        "skipped": (
            skipped_no_ref + skipped_older_amdt
        ),
        "skipped_no_ref": skipped_no_ref,
        "skipped_older_amdt": skipped_older_amdt,
        "pages": len(index),
        "cycle": cycle_label,
        "cycle_num": cycle_num,
    }


def transfer_pages_to_base(
    pdf_path: Path,
    store_dir: Path,
    cycle: str,
    on_progress: Callable[
        [int, str], None
    ]
    | None = None,
    source_name: str = "",
) -> dict:
    """Transfert incrémental = merge atomique (compatibilité API existante)."""
    return merge_pages_to_base(
        pdf_path,
        store_dir,
        cycle,
        on_progress,
        source_name,
        op_type="transfer",
    )


def compare_item_to_base(
    item: dict,
    project_dir: Path,
    base_text: str = "",
    base_image: bytes | None = None,
    new_image: bytes | None = None,
    base_date: str = "",
    new_date: str = "",
    volume_id: str | None = None,
    new_text: str = "",
    neighbours: dict | None = None,
) -> str:
    """Compare la version de base et la nouvelle version pour UNE modification.

    - cartes (images)  : les deux images de page sont envoyées à Gemini ;
    - tableaux / textes : le texte de la page de base et l'extrait de la
      modification sont comparés.

    Renvoie la synthèse comparative (« ancienne valeur → nouvelle valeur »,
    une ligne par valeur). Ne touche ni au cache IA ni aux champs de la ligne :
    la persistance incombe à l'appelant. Réutilise SYSTEM_PROMPT et la bascule
    de modèles de run_ai_enrichment.
    """
    system_prompt = _system_prompt_for_volume(
        project_dir,
        volume_id or item.get("volume_id"),
    )

    api_key = read_gemini_api_key(project_dir)

    if not api_key:
        raise RuntimeError("Clé API Gemini absente (.env).")

    # Délai maximal par appel HTTP (180 s) : sans borne, une réponse
    # bloquée laisserait la comparaison « tourner en rond » indéfiniment
    # côté interface (et la ligne verrouillée côté serveur).
    client_kwargs = {"api_key": api_key}
    if hasattr(types, "HttpOptions"):
        client_kwargs["http_options"] = types.HttpOptions(
            timeout=180_000
        )

    client = genai.Client(**client_kwargs)

    models = list_candidate_models(client)

    modification = {
        "reference_aip": item.get("ref_aip", ""),
        "oaci": item.get("oaci", ""),
        "categorie": item.get("category", ""),
        "marqueur": item.get("action", ""),
        "position_page": item.get("bbox"),
        "extrait_nouvelle_version": compact_extract(
            item.get("extrait_brut", "")
        ),
    }

    if new_text:
        modification["texte_nouvelle_version"] = compact_extract(
            new_text, max_length=4000
        )

    if neighbours:
        modification["voisins_emplacement_vide"] = neighbours

    header = (
        "Tu compares la version de base (cycle précédent) et la nouvelle "
        "version (amendement AIRAC) de la MÊME page AIP.\n"
        "Concentre-toi UNIQUEEMENT sur la modification décrite dans "
        "« modification » — ignore tout le reste de la page.\n"
        "Écris le résultat dans le champ « synthese » : pour chaque valeur "
        "modifiée par cette modification, une ligne de la forme "
        "« ancienne valeur → nouvelle valeur ».\n"
        "Une seule ligne par valeur modifiée. Ne liste pas les valeurs "
        "inchangées. N'invente rien : si l'ancienne valeur est introuvable "
        "dans la version de base, écris "
        "« introuvable dans la version de base → nouvelle valeur ».\n"
    )

    header += (
        "Cas particulier — suppression à emplacement vide : si "
        "« voisins_emplacement_vide » est présent, l'élément "
        "supprimé a disparu de la nouvelle page (emplacement vide "
        "entre les lignes « avant » et « apres ») ; son nom n'existe "
        "que dans « version_de_base » : entre ces deux mêmes "
        "voisins dans la version de base, l'élément présent en base "
        "et absent de la nouvelle version est l'élément supprimé — "
        "nomme-le (« ancien nom → supprimé »).\n"
        if neighbours
        else ""
    )

    if base_image and new_image:
        contents = [
            header
            + (
                "Image 1 = version de base (ancienne). "
                "Image 2 = nouvelle version (amendement).\n"
            )
            + json.dumps(
                {
                    "modification": modification,
                    "date_version_base": base_date,
                    "date_nouvelle_version": new_date,
                },
                ensure_ascii=False,
            ),
            types.Part.from_bytes(
                data=base_image,
                mime_type="image/jpeg",
            ),
            types.Part.from_bytes(
                data=new_image,
                mime_type="image/png",
            ),
        ]
    else:
        payload = {
            "modification": modification,
            "version_de_base": {
                "date": base_date,
                "texte": compact_extract(
                    base_text or "",
                    max_length=6000,
                ),
            },
            "date_nouvelle_version": new_date,
        }

        contents = [
            header
            + (
                "« version_de_base » = contenu de l'ancienne page "
                "(cycle précédent). "
            )
            + json.dumps(payload, ensure_ascii=False)
        ]

    last_error = "Réponse IA vide ou invalide."

    for model in models:
        try:
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=0.1,
                    response_mime_type="application/json",
                    response_schema=list[BlockAISummary],
                ),
            )

            results = json.loads(
                response.text or "[]"
            )

            if (
                results
                and isinstance(results[0], dict)
                and str(results[0].get("synthese") or "").strip()
            ):
                return str(results[0]["synthese"]).strip()

            last_error = "Réponse IA vide ou invalide."
        except Exception as error:
            last_error = str(error)

            message = last_error.lower()

            if any(
                token in message
                for token in (
                    "404",
                    "quota",
                    "429",
                    "503",
                    "unavailable",
                )
            ):
                continue

            break

    raise RuntimeError(
        f"Échec de la comparaison IA : {last_error}"
    )
