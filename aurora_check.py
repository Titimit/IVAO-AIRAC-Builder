"""Vérification des relevés cochés contre un snapshot SectorFiles Aurora.

Le snapshot est le contenu du dossier ``SectorFiles`` d'un zip de branche
Aurora importé dans l'application (voir ``web_app``). L'indexation lit les
fichiers texte Aurora (``.fix``, ``.rwy``, ``.apt``, ``.atc``, ``.vor``,
``.ndb``) en distinguant les lignes actives des lignes commentées (``//…``).

La vérification est déterministe et champ par champ : une valeur attendue
est extraite du relevé (synthèse, extrait brut, comparaison ancien →
nouveau quand elle existe), puis comparée à **toutes** les occurrences
actives de l'entité — les fichiers secteurs dupliquent volontairement les
entités (Commun + FIR + UIR), donc une seule copie divergente signale un
oubli. L'IA n'intervient qu'en repli, sur demande explicite, pour les
correspondances ambiguës (voir ``aurora_ai_suggest``).
"""

import math
import re
from collections import defaultdict
from pathlib import Path


COORD_TOLERANCE_DEG = 1.0 / 3600  # 1 seconde d'arc

VERDICTS = (
    "ok",
    "a_corriger",
    "manquant",
    "a_supprimer",
    "ambigu",
    "hors_perimetre",
)

# ---------------------------------------------------------------------------
# Coordonnées
# ---------------------------------------------------------------------------

_AURORA_COORD_RE = re.compile(
    r"^([NSEW])(\d{1,3})\.(\d{2})\.(\d{1,2}(?:\.\d+)?)$"
)
_DMS_COORD_RE = re.compile(
    r"(\d{1,3})°\s*(\d{1,2})['′]\s*(\d{1,2}(?:[.,]\d+)?)\s*(?:\"|″)?\s*([NSEW])"
)


def parse_aurora_coord(text):
    """« N045.30.51.960 » -> 45.5144333 (None si illisible)."""
    match = _AURORA_COORD_RE.match((text or "").strip())
    if not match:
        return None
    hemi, deg, minutes, seconds = match.groups()
    value = int(deg) + int(minutes) / 60 + float(seconds) / 3600
    return -value if hemi in ("S", "W") else value


def extract_coord_pairs(text):
    """Paires (lat, lon) en degrés décimaux depuis un texte AIP/IA.

    Gère le format « 45°31'10.57\"N 003°44'47.60\"E ». Les valeurs sont
    lues dans l'ordre : une latitude (N/S) puis la longitude (E/W) suivante.
    """
    pairs = []
    pending_lat = None
    for match in _DMS_COORD_RE.finditer(text or ""):
        deg, minutes, seconds, hemi = match.groups()
        value = (
            int(deg)
            + int(minutes) / 60
            + float(seconds.replace(",", ".")) / 3600
        )
        if hemi in ("N", "S"):
            if hemi == "S":
                value = -value
            pending_lat = value
        elif pending_lat is not None:
            if hemi == "W":
                value = -value
            pairs.append((round(pending_lat, 7), round(value, 7)))
            pending_lat = None
    return pairs


def _close(a, b):
    return a is not None and b is not None and abs(a - b) <= COORD_TOLERANCE_DEG


def _pair_close(expected, found_lat, found_lon):
    return _close(expected[0], found_lat) and _close(expected[1], found_lon)


# ---------------------------------------------------------------------------
# Indexation des fichiers secteurs
# ---------------------------------------------------------------------------

_KIND_BY_EXTENSION = {
    ".fix": "fix",
    ".rwy": "runway",
    ".apt": "airport",
    ".atc": "atc",
    ".vor": "vor",
    ".ndb": "ndb",
}


def _entity_lines(path):
    """Yield (line_no, commented, fields) for one Aurora text file."""
    text = path.read_text(encoding="utf-8", errors="replace")
    for line_no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        commented = line.startswith("//")
        body = line[2:].strip() if commented else line
        if not body:
            continue  # '//' seul : séparateur de bloc (fréquent en .atc)
        yield line_no, commented, [field.strip() for field in body.split(";")]


def build_sector_index(sector_root):
    """Indexe les entités v1 d'un dossier SectorFiles.

    Retourne {kind: {clé: [occurrences]}} où chaque occurrence vaut
    {"file", "line", "active", "fields"} — "file" relatif à sector_root.
    """
    root = Path(sector_root)
    index = {kind: defaultdict(list) for kind in _KIND_BY_EXTENSION.values()}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        kind = _KIND_BY_EXTENSION.get(path.suffix.lower())
        if not kind:
            continue
        rel = path.relative_to(root).as_posix()
        for line_no, commented, fields in _entity_lines(path):
            if not fields or not fields[0]:
                continue
            key = fields[0].upper()
            if kind == "atc" and not re.match(r"^[A-Z0-9_]+$", key):
                continue
            index[kind][key].append(
                {
                    "file": rel,
                    "line": line_no,
                    "active": not commented,
                    "fields": fields,
                }
            )
    return {kind: dict(values) for kind, values in index.items()}


def _occ_view(occ, found, candidate=False):
    return {
        "file": occ["file"],
        "line": occ["line"],
        "active": occ["active"],
        "found": found,
        "candidate": bool(candidate),
    }


def _find_runway_candidates(index, expected):
    """OACI dont une ligne de piste active correspond aux valeurs attendues.

    Sert quand le relevé ne nomme pas l'aérodrome (ex. AD 1.3) : les
    coordonnées des seuils (à défaut, la paire de QFU) désignent le candidat.
    """
    coords = expected.get("coords") or []
    bearings = {int(b) % 360 for b in (expected.get("bearings") or [])}
    if not coords and not bearings:
        return {}
    by_oaci = {}
    for oaci_key, occs in index.get("runway", {}).items():
        for occ in occs:
            if not occ["active"] or len(occ["fields"]) < 11:
                continue
            fields = occ["fields"]
            if coords:
                points = [
                    (parse_aurora_coord(fields[7]), parse_aurora_coord(fields[8])),
                    (parse_aurora_coord(fields[9]), parse_aurora_coord(fields[10])),
                ]
                if not any(
                    lat is not None
                    and lon is not None
                    and _box_dist_as(pair, (lat, lon)) <= 5.0
                    for pair in coords
                    for lat, lon in points
                ):
                    continue
            elif bearings:
                row = set()
                for i in (5, 6):
                    try:
                        row.add(int(fields[i]) % 360)
                    except ValueError:
                        pass
                if not bearings.issubset(row):
                    continue
            by_oaci.setdefault(oaci_key, []).append(occ)
    return by_oaci


def _find_fix_candidates(index, pair):
    by_name = {}
    for name, occs in index.get("fix", {}).items():
        for occ in occs:
            if not occ["active"] or len(occ["fields"]) < 3:
                continue
            if _pair_close(
                pair,
                parse_aurora_coord(occ["fields"][1]),
                parse_aurora_coord(occ["fields"][2]),
            ):
                by_name.setdefault(name, []).append(occ)
    return by_name


def _find_airport_candidates(index, pair):
    by_oaci = {}
    for oaci_key, occs in index.get("airport", {}).items():
        for occ in occs:
            if not occ["active"] or len(occ["fields"]) < 5:
                continue
            if _pair_close(
                pair,
                parse_aurora_coord(occ["fields"][3]),
                parse_aurora_coord(occ["fields"][4]),
            ):
                by_oaci.setdefault(oaci_key, []).append(occ)
    return by_oaci


# ---------------------------------------------------------------------------
# Extraction depuis un relevé
# ---------------------------------------------------------------------------


def _intent(item):
    text = f"{item.get('action') or ''} {item.get('summary') or ''}".lower()
    if re.search(r"supprim|retir|effac|rayé|\bnil\b", text):
        return "suppression"
    if re.search(r"création|créé|ajout|nouveau|nouvelle|mise en service", text):
        return "creation"
    return "modification"


def _find_oaci(item, text, index):
    own = (item.get("oaci") or "").upper()
    if own and (own in index.get("runway", {}) or own in index.get("airport", {})):
        return own
    for candidate in re.findall(r"\b[A-Z]{4}\b", text or ""):
        if candidate in index.get("runway", {}) or candidate in index.get("airport", {}):
            return candidate
    if own:
        return own
    # OACI cité dans le résumé mais absent des index (ex. aérodrome non
    # encore codé) : le retenir plutôt qu'un recoupement hasardeux.
    for candidate in re.findall(r"\b[A-Z]{4}\b", item.get("summary") or ""):
        return candidate
    return None


def _find_fix_name(item, text, index):
    summary = item.get("summary") or ""
    match = re.match(r"\s*([A-Za-z0-9]{2,5})\b", summary)
    if match and match.group(1).upper() in index.get("fix", {}):
        return match.group(1).upper()
    known = index.get("fix", {})
    for token in re.findall(r"\b[A-Za-z0-9]{2,5}\b", text or ""):
        if token.upper() in known:
            return token.upper()
    if match and re.fullmatch(r"[A-Za-z]{5}", match.group(1)):
        return match.group(1).upper()
    return None


_DESIGNATOR_RE = re.compile(
    r"(?<!\d)(0?[1-9]|[12]\d|3[0-6])([LRC])?\s*/\s*"
    r"(0?[1-9]|[12]\d|3[0-6])([LRC])?(?!\d)",
    re.IGNORECASE,
)


def _designator_pairs(text):
    """Toutes les paires de désignateurs explicites (« 18L/36R », …)."""
    pairs = []
    seen = set()
    for match in _DESIGNATOR_RE.finditer(text or ""):
        first = f"{int(match.group(1)):02d}{(match.group(2) or '').upper()}"
        second = f"{int(match.group(3)):02d}{(match.group(4) or '').upper()}"
        key = frozenset((first, second))
        if key not in seen:
            seen.add(key)
            pairs.append([first, second])
    return pairs


def _designators(text):
    """Première paire de désignateurs d'un texte ([] si aucune)."""
    pairs = _designator_pairs(text)
    return pairs[0] if pairs else []


def _expected_designator_pairs(expected):
    """Paires attendues normalisées (ancien format plat ou nouveau)."""
    raw = expected.get("designators") or []
    pairs = set()
    if raw and isinstance(raw[0], (list, tuple)):
        for pair in raw:
            if len(pair) == 2:
                pairs.add(
                    frozenset(_norm_designator(d) for d in pair)
                )
    elif len(raw) == 2:
        pairs.add(frozenset(_norm_designator(d) for d in raw))
    return pairs


def _norm_designator(value):
    text = (value or "").strip().upper()
    match = re.match(r"^(\d{1,2})([LRC]?)$", text)
    if not match:
        return text
    return f"{int(match.group(1)):02d}{match.group(2)}"


def _bearings(text, generic=True):
    """QFU attendus : paire explicite d'abord, sinon valeurs en degrés."""
    match = re.search(
        r"QFU[^0-9]{0,12}(\d{2,3})\s*(?:/|-|→|->)\s*(\d{2,3})",
        text or "",
        re.IGNORECASE,
    )
    if match:
        return [int(match.group(1)) % 360, int(match.group(2)) % 360]
    if not generic:
        return []
    values = []
    for found in re.finditer(r"(?<!\d)(\d{1,3})°(?![\d'′])", text or ""):
        value = int(found.group(1))
        if value <= 360 and value not in values:
            values.append(value)
    return values


def _frequencies(text):
    return re.findall(r"\b(\d{2,3}\.\d{2,3})\b", text or "")


def _elevations_ft(text):
    values = []
    for found in re.finditer(r"(\d{2,5})\s*(?:ft|FT)\b", text or ""):
        value = int(found.group(1))
        if value not in values:
            values.append(value)
    return values


def classify_item(item, index):
    """Type d'entité + clé + valeurs attendues + indice de confiance."""
    summary = item.get("summary") or ""
    extrait = item.get("extrait_brut") or ""
    text = f"{summary} {extrait}"
    tag = (item.get("tag") or "").lower()
    ref = (item.get("ref_aip") or "").upper()
    category = (item.get("category") or "").lower()
    intent = _intent(item)

    summary_pairs = extract_coord_pairs(summary)
    extrait_pairs = extract_coord_pairs(extrait)

    def done(entity_type, key, expected, confidence, notes=None):
        return {
            "entity_type": entity_type,
            "key": key,
            "expected": expected,
            "intent": intent,
            "confidence": confidence,
            "notes": notes or [],
        }

    # Hydrobase : plan d'eau, non codé dans les fichiers secteurs.
    if re.search(r"hydrobase|hydravion", text, re.I):
        return done(
            "autre",
            {},
            {},
            "low",
            ["Hydrobase : plan d'eau non codé dans les fichiers secteurs "
             "(.rwy/.apt) — hors périmètre v1."],
        )

    # FIX (ENR 4.4 : points de report)
    if ref.startswith("ENR 4.4") or category == "fixs":
        name = _find_fix_name(item, text, index)
        pairs = summary_pairs or extrait_pairs
        expected = {"coords": [list(pairs[0])]} if pairs else {}
        return done(
            "fix",
            {"name": name},
            expected,
            "high" if name and pairs else ("medium" if name or pairs else "low"),
        )

    if "piste" in tag:
        oaci = _find_oaci(item, text, index)
        bearings = _bearings(summary) or _bearings(extrait, generic=False)
        pairs = summary_pairs or extrait_pairs[:8]
        expected = {}
        designators = _designator_pairs(summary) or _designator_pairs(extrait)
        if designators:
            expected["designators"] = designators
        if bearings:
            expected["bearings"] = bearings
        if pairs:
            expected["coords"] = [list(p) for p in pairs[:8]]
        notes = []
        if re.search(r"dimension|longueur|largeur|surface|revêtue", text, re.I):
            notes.append(
                "Dimensions/surface : non encodées dans les fichiers (.rwy) "
                "— hors périmètre, pas un écart."
            )
        return done(
            "runway",
            {"oaci": oaci},
            expected,
            "high" if oaci and expected else ("medium" if oaci else "low"),
            notes,
        )

    if "navaid" in tag or category in ("vor / ndb", "vor/ndb"):
        freqs = _frequencies(summary) or _frequencies(extrait)
        return done(
            "vor_ndb",
            {},
            {"freq": freqs[0]} if freqs else {},
            "medium" if freqs else "low",
        )

    if "fréquence" in tag or "frequence" in tag:
        callsigns = re.findall(
            r"\b([A-Z0-9]{2,5}(?:_[A-Z0-9]+){1,2})\b", text.upper()
        )
        callsign = next(
            (c for c in callsigns if c in index.get("atc", {})), None
        )
        if not callsign and callsigns:
            # Indicatif cité mais absent : le retenir pour un verdict précis
            # (manquant/a_corriger), plutôt qu'une recherche par fréquence.
            callsign = callsigns[0]
        freqs = _frequencies(summary) or _frequencies(extrait)
        expected = {"freq": freqs[0]} if freqs else {}
        return done(
            "atc",
            {"callsign": callsign},
            expected,
            "high" if callsign and freqs else "medium" if (callsign or freqs) else "low",
        )

    if "coordonnées" in tag or "coordonnees" in tag:
        name = _find_fix_name(item, text, index)
        oaci = _find_oaci(item, text, index)
        pairs = summary_pairs or extrait_pairs
        if name and pairs and not re.search(r"piste|runway|seuil|qfu", text, re.I):
            return done(
                "fix",
                {"name": name},
                {"coords": [list(pairs[0])]},
                "high",
            )
        if oaci:
            kind = "runway" if oaci in index.get("runway", {}) and re.search(
                r"piste|runway|seuil|qfu", text, re.I
            ) else "airport"
            expected = {"coords": [list(p) for p in pairs[:4]]} if pairs else {}
            elevs = _elevations_ft(summary)
            if elevs:
                expected["elevations_ft"] = elevs
            return done(kind, {"oaci": oaci}, expected, "high" if pairs else "medium")
        if name:
            return done("fix", {"name": name}, {}, "medium")

    if ref.startswith("AD"):
        oaci = _find_oaci(item, text, index)
        if re.search(r"piste|runway|qfu|seuil|piste", text, re.I):
            bearings = _bearings(summary) or _bearings(extrait, generic=False)
            expected = {}
            designators = _designator_pairs(summary) or _designator_pairs(extrait)
            if designators:
                expected["designators"] = designators
            if bearings:
                expected["bearings"] = bearings
            pairs = summary_pairs or extrait_pairs[:8]
            if pairs:
                expected["coords"] = [list(p) for p in pairs[:8]]
            return done(
                "runway",
                {"oaci": oaci},
                expected,
                "high" if oaci and expected else ("medium" if oaci else "low"),
            )
        pairs = summary_pairs or extrait_pairs
        expected = {"coords": [list(pairs[0])]} if pairs else {}
        elevs = _elevations_ft(summary)
        if elevs:
            expected["elevations_ft"] = elevs
        return done(
            "airport",
            {"oaci": oaci},
            expected,
            "high" if oaci and expected else ("medium" if oaci else "low"),
        )

    if "administratif" in tag:
        return done("autre", {}, {}, "low", ["Tag administratif : aucun fichier secteur attendu."])

    return done("autre", {}, {}, "low")


# ---------------------------------------------------------------------------
# Vérifications par type
# ---------------------------------------------------------------------------


def _split_occs(occs):
    return [o for o in occs if o["active"]], [o for o in occs if not o["active"]]


def _check_fix(item, cls, index):
    name = (cls["key"].get("name") or "").upper()
    occs = index.get("fix", {}).get(name, []) if name else []
    active, commented = _split_occs(occs)
    expected_coords = (cls["expected"].get("coords") or [None])[0]
    views = [
        _occ_view(o, {"lat": o["fields"][1] if len(o["fields"]) > 1 else "",
                      "lon": o["fields"][2] if len(o["fields"]) > 2 else ""})
        for o in occs
    ]
    if cls["intent"] == "suppression":
        verdict = "a_supprimer" if active else "ok"
        return verdict, views, [] if active else ["Aucune occurrence active."]
    extra_notes = []
    if not name:
        candidates = (
            _find_fix_candidates(index, expected_coords) if expected_coords else {}
        )
        if len(candidates) == 1:
            name = next(iter(candidates)).upper()
            cls["key"]["name"] = name
            cls["confidence"] = "medium"
            occs = index.get("fix", {}).get(name, [])
            active, commented = _split_occs(occs)
            views = [
                _occ_view(o, {"lat": o["fields"][1] if len(o["fields"]) > 1 else "",
                              "lon": o["fields"][2] if len(o["fields"]) > 2 else ""})
                for o in occs
            ]
            extra_notes.append(f"Point identifié par ses coordonnées : {name}.")
        elif len(candidates) > 1:
            cand_views = []
            for cand_name in sorted(candidates)[:10]:
                occ = candidates[cand_name][0]
                cand_views.append(
                    _occ_view(
                        occ,
                        {"lat": occ["fields"][1] if len(occ["fields"]) > 1 else "",
                         "lon": occ["fields"][2] if len(occ["fields"]) > 2 else ""},
                        candidate=True,
                    )
                )
            names = ", ".join(sorted(candidates)[:10])
            return "ambigu", cand_views, [
                f"Plusieurs points aux mêmes coordonnées : {names}. "
                "Vérifiez lequel est concerné."
            ]
        else:
            return "ambigu", [], [
                "Nom du point introuvable dans le relevé et aucune "
                "occurrence aux coordonnées attendues."
            ]
    if not active:
        notes = ["Occurrence(s) commentée(s) seulement."] if commented else ["Aucune occurrence dans les fichiers."]
        return "manquant", views, extra_notes + notes
    if not expected_coords:
        return "ambigu", views, extra_notes + ["Coordonnées attendues introuvables dans le relevé."]
    bad = []
    for occ in active:
        lat = parse_aurora_coord(occ["fields"][1]) if len(occ["fields"]) > 1 else None
        lon = parse_aurora_coord(occ["fields"][2]) if len(occ["fields"]) > 2 else None
        if not _pair_close(expected_coords, lat, lon):
            bad.append(occ)
    if bad:
        bad_views = [
            _occ_view(
                o,
                {
                    "lat": o["fields"][1] if len(o["fields"]) > 1 else "",
                    "lon": o["fields"][2] if len(o["fields"]) > 2 else "",
                },
            )
            for o in bad
        ]
        ecarts = []
        for occ in bad:
            lat = parse_aurora_coord(occ["fields"][1]) if len(occ["fields"]) > 1 else None
            lon = parse_aurora_coord(occ["fields"][2]) if len(occ["fields"]) > 2 else None
            if lat is not None and lon is not None and expected_coords:
                ecarts.append(
                    max(
                        abs(expected_coords[0] - lat),
                        abs(expected_coords[1] - lon),
                    )
                    * 3600
                )
        ecart_notes = (
            [f"Écart max : {max(ecarts):.1f}″."]
            if ecarts and max(ecarts) > 1.0
            else []
        )
        return "a_corriger", bad_views, \
            extra_notes + ecart_notes + [f"{len(active) - len(bad)}/{len(active)} occurrence(s) conforme(s)."]
    return "ok", views, extra_notes


def _runway_found(fields):
    def _int(i):
        try:
            return int(fields[i])
        except Exception:
            return None

    return {
        "designators": [fields[1], fields[2]] if len(fields) > 2 else [],
        "elevations_ft": [fields[3], fields[4]] if len(fields) > 4 else [],
        "bearings": [fields[5], fields[6]] if len(fields) > 6 else [],
        "threshold_coords": [
            [fields[7], fields[8]] if len(fields) > 8 else [],
            [fields[9], fields[10]] if len(fields) > 10 else [],
        ],
    }


def _runway_concerned(occ, expected):
    """La ligne de piste est-elle visée par ce relevé ?

    Un aérodrome peut avoir plusieurs pistes : seules celles que le relevé
    désigne (désignateurs, à défaut coordonnées de seuil concordantes, à
    défaut paire de QFU) entrent dans la vérification.
    """
    fields = occ["fields"]
    if len(fields) < 11:
        return False
    des_pairs = _expected_designator_pairs(expected)
    if des_pairs:
        row_des = frozenset(
            {_norm_designator(fields[1]), _norm_designator(fields[2])}
        )
        if row_des in des_pairs:
            return True
    coords = expected.get("coords") or []
    if coords:
        points = [
            (parse_aurora_coord(fields[7]), parse_aurora_coord(fields[8])),
            (parse_aurora_coord(fields[9]), parse_aurora_coord(fields[10])),
        ]
        if any(
            _pair_close(pair, lat, lon) for pair in coords for lat, lon in points
        ):
            return True
    bearings = expected.get("bearings") or []
    if bearings:
        row = set()
        for i in (5, 6):
            try:
                row.add(int(fields[i]) % 360)
            except ValueError:
                pass
        if {int(b) % 360 for b in bearings}.issubset(row):
            return True
    return False


def _row_matches_runway(occ, expected):
    fields = occ["fields"]
    if len(fields) < 11:
        return False
    bearings = expected.get("bearings") or []
    des_pairs = _expected_designator_pairs(expected)
    # Désignateurs durs seulement sans QFU attendu : cités depuis les QFU,
    # ils sont arrondis (ex. piste 01 aux QFU 016/196) et ne doivent pas
    # faire échouer une ligne dont les QFU concordent. Un relevé peut
    # viser plusieurs pistes : la ligne passe si ses désignateurs sont
    # l'une des paires attendues.
    if des_pairs and not bearings:
        row_des = frozenset(
            {_norm_designator(fields[1]), _norm_designator(fields[2])}
        )
        if row_des not in des_pairs:
            return False
    if bearings:
        row = []
        for i in (5, 6):
            try:
                row.append(int(fields[i]) % 360)
            except ValueError:
                pass
        wanted = {int(b) % 360 for b in bearings}
        if len(wanted) >= 2:
            if set(row) != wanted:
                return False
        elif wanted and not wanted.issubset(set(row)):
            return False
    coords = expected.get("coords") or []
    if coords:
        conforme, _ecart = _runway_row_coords_status(occ, expected)
        if not conforme:
            return False
    return True


def _box_dist_as(a, b):
    """Distance 'boîte' en secondes d'arc entre deux (lat, lon)."""
    return max(abs(a[0] - b[0]), abs(a[1] - b[1])) * 3600


def _along_axis_twin(flat, flon, elat, elon, qfu_deg):
    """L'écart relevé/fichier est-il longitudinal (seuil vs extrémité) ?"""
    dy = (elat - flat) * 111320.0
    dx = (elon - flon) * 111320.0 * math.cos(math.radians(flat))
    q = math.radians(qfu_deg)
    along = abs(dx * math.sin(q) + dy * math.cos(q))
    lateral = abs(dx * math.cos(q) - dy * math.sin(q))
    return along <= 160 and lateral <= 45


def _runway_row_coords_status(occ, expected):
    """(conforme, écart_max_en_secondes) pour les coordonnées d'une ligne.

    L'AIP (AD 2.12) publie pour chaque direction le seuil **et**
    l'extrémité de piste, séparés de quelques dizaines de mètres le long
    de l'axe ; les fichiers ``.rwy`` codent les seuils. Un seuil fichier
    est donc conforme si la coordonnée attendue la plus proche est son
    seuil (≤1″) ou son extrémité jumelle (≤160 m le long de l'axe).
    Un seuil sans coordonnée attendue proche (>30″) n'est pas évalué
    (le relevé peut ne couvrir qu'une partie de la piste).
    """
    fields = occ["fields"]
    coords = expected.get("coords") or []
    if not coords or len(fields) < 11:
        return True, 0.0
    points = [
        (parse_aurora_coord(fields[7]), parse_aurora_coord(fields[8])),
        (parse_aurora_coord(fields[9]), parse_aurora_coord(fields[10])),
    ]
    try:
        qfu = int(fields[5]) % 360
    except Exception:
        qfu = int((expected.get("bearings") or [0])[0]) % 360
    evaluated = False
    max_ecart = 0.0
    for flat, flon in points:
        if flat is None or flon is None:
            continue
        best = min(coords, key=lambda e: _box_dist_as(e, (flat, flon)))
        dist = _box_dist_as(best, (flat, flon))
        if dist > 30.0:
            continue
        evaluated = True
        max_ecart = max(max_ecart, dist)
        if dist <= 1.0:
            continue
        if not _along_axis_twin(flat, flon, best[0], best[1], qfu):
            return False, max_ecart
    if not evaluated:
        return False, max_ecart
    return True, max_ecart


def _check_runway(item, cls, index):
    oaci = (cls["key"].get("oaci") or "").upper()
    occs = index.get("runway", {}).get(oaci, []) if oaci else []
    active, commented = _split_occs(occs)
    if cls["intent"] == "suppression":
        verdict = "a_supprimer" if active else "ok"
        return verdict, [_occ_view(o, _runway_found(o["fields"])) for o in occs], []
    extra_notes = []
    if not oaci:
        # Le relevé ne nomme pas l'aérodrome : recoupement par les
        # coordonnées des seuils (à défaut la paire de QFU).
        candidates = _find_runway_candidates(index, cls["expected"])
        if len(candidates) == 1:
            oaci = next(iter(candidates)).upper()
            cls["key"]["oaci"] = oaci
            cls["confidence"] = "medium"
            occs = index.get("runway", {}).get(oaci, [])
            active, commented = _split_occs(occs)
            extra_notes.append(
                f"OACI identifié par recoupement (coordonnées/QFU) : {oaci}."
            )
        elif len(candidates) > 1:
            views = []
            for cand_oaci in sorted(candidates)[:10]:
                occ = candidates[cand_oaci][0]
                views.append(
                    _occ_view(occ, _runway_found(occ["fields"]), candidate=True)
                )
            names = ", ".join(sorted(candidates)[:10])
            return "ambigu", views, list(cls["notes"]) + [
                f"Plusieurs aérodromes correspondent : {names}. "
                "Vérifiez lequel est concerné."
            ]
        else:
            return "ambigu", [], list(cls["notes"]) + [
                "OACI introuvable dans le relevé et aucune piste ne "
                "correspond aux coordonnées/QFU attendus."
            ]
    if not active:
        return "manquant", [_occ_view(o, _runway_found(o["fields"])) for o in occs], \
            extra_notes + ["Aucune piste active pour cet aérodrome."]
    if not cls["expected"]:
        notes = extra_notes + list(cls["notes"])
        if re.search(r"dimension|longueur|largeur|surface|revêtue", (item.get("summary") or "") + (item.get("extrait_brut") or ""), re.I):
            return "hors_perimetre", [_occ_view(o, _runway_found(o["fields"])) for o in active], notes
        return "ambigu", [_occ_view(o, _runway_found(o["fields"])) for o in active], \
            notes + ["Aucune valeur attendue extractible (QFU/coordonnées)."]
    pool = [o for o in active if _runway_concerned(o, cls["expected"])] or active
    max_ecart = 0.0
    if cls["expected"].get("coords"):
        for o in pool:
            _conf, ec = _runway_row_coords_status(o, cls["expected"])
            max_ecart = max(max_ecart, ec)
    ecart_notes = (
        [f"Écart seuil relevé/fichier max : {max_ecart:.1f}″ "
         "(extrémité/seuil le long de l'axe)."]
        if max_ecart > 1.0
        else []
    )
    bad = [o for o in pool if not _row_matches_runway(o, cls["expected"])]
    if bad:
        return "a_corriger", [_occ_view(o, _runway_found(o["fields"])) for o in bad], \
            extra_notes + ecart_notes + [f"{len(pool) - len(bad)}/{len(pool)} ligne(s) de piste conforme(s)."]
    return "ok", [_occ_view(o, _runway_found(o["fields"])) for o in pool], extra_notes + ecart_notes + list(cls["notes"])


def _check_airport(item, cls, index):
    oaci = (cls["key"].get("oaci") or "").upper()
    occs = index.get("airport", {}).get(oaci, []) if oaci else []
    active, commented = _split_occs(occs)

    def found(fields):
        return {
            "elevation_ft": fields[1] if len(fields) > 1 else "",
            "coords": [fields[3], fields[4]] if len(fields) > 4 else [],
            "name": fields[5] if len(fields) > 5 else "",
        }

    if cls["intent"] == "suppression":
        return ("a_supprimer" if active else "ok"), [_occ_view(o, found(o["fields"])) for o in occs], []
    extra_notes = []
    if not oaci:
        pair = (cls["expected"].get("coords") or [None])[0]
        candidates = _find_airport_candidates(index, pair) if pair else {}
        if len(candidates) == 1:
            oaci = next(iter(candidates)).upper()
            cls["key"]["oaci"] = oaci
            cls["confidence"] = "medium"
            occs = index.get("airport", {}).get(oaci, [])
            active, commented = _split_occs(occs)
            extra_notes.append(
                f"OACI identifié par ses coordonnées : {oaci}."
            )
        elif len(candidates) > 1:
            views = []
            for cand_oaci in sorted(candidates)[:10]:
                occ = candidates[cand_oaci][0]
                views.append(_occ_view(occ, found(occ["fields"]), candidate=True))
            names = ", ".join(sorted(candidates)[:10])
            return "ambigu", views, [
                f"Plusieurs aérodromes aux mêmes coordonnées : {names}. "
                "Vérifiez lequel est concerné."
            ]
        else:
            return "ambigu", [], [
                "OACI introuvable dans le relevé et aucune occurrence "
                "aux coordonnées attendues."
            ]
    if not active:
        return "manquant", [_occ_view(o, found(o["fields"])) for o in occs], extra_notes + ["Aérodrome absent des fichiers."]
    coords = (cls["expected"].get("coords") or [None])[0]
    elevs = cls["expected"].get("elevations_ft") or []
    if not coords and not elevs:
        return "ambigu", [_occ_view(o, found(o["fields"])) for o in active], \
            extra_notes + ["Coordonnées/altitude attendues introuvables dans le relevé."]
    bad = []
    for occ in active:
        f = occ["fields"]
        ok = True
        if coords and len(f) > 4:
            ok = _pair_close(coords, parse_aurora_coord(f[3]), parse_aurora_coord(f[4]))
        if ok and elevs and len(f) > 1:
            try:
                ok = int(f[1]) in {int(e) for e in elevs}
            except ValueError:
                ok = False
        if not ok:
            bad.append(occ)
    if bad:
        return "a_corriger", [_occ_view(o, found(o["fields"])) for o in bad], \
            extra_notes + [f"{len(active) - len(bad)}/{len(active)} occurrence(s) conforme(s)."]
    return "ok", [_occ_view(o, found(o["fields"])) for o in occs], extra_notes


def _check_atc(item, cls, index):
    callsign = (cls["key"].get("callsign") or "").upper()
    freq = cls["expected"].get("freq")
    occs = index.get("atc", {}).get(callsign, []) if callsign else []
    active, commented = _split_occs(occs)

    def found(fields):
        return {"freq": fields[1] if len(fields) > 1 else ""}

    if cls["intent"] == "suppression":
        return ("a_supprimer" if active else "ok"), [_occ_view(o, found(o["fields"])) for o in occs], []
    if callsign and active:
        if not freq:
            return "ambigu", [_occ_view(o, found(o["fields"])) for o in active], \
                ["Fréquence attendue introuvable dans le relevé."]
        bad = [o for o in active if (o["fields"][1] if len(o["fields"]) > 1 else "") != freq]
        if bad:
            return "a_corriger", [_occ_view(o, found(o["fields"])) for o in bad], \
                [f"Attendu {freq} MHz."]
        return "ok", [_occ_view(o, found(o["fields"])) for o in active], []
    if callsign and not active:
        return "manquant", [_occ_view(o, found(o["fields"])) for o in occs], \
            ["Position absente (ou commentée seulement)."]
    if freq:
        hits = []
        for occs_for_call in index.get("atc", {}).values():
            for occ in occs_for_call:
                if occ["active"] and len(occ["fields"]) > 1 and occ["fields"][1] == freq:
                    hits.append(occ)
        if hits:
            return "ok", [_occ_view(o, found(o["fields"])) for o in hits[:10]], \
                ["Fréquence retrouvée active, indicatif non identifié dans le relevé (confiance moyenne)."]
        return "ambigu", [], [f"Fréquence {freq} MHz introuvable dans les fichiers, indicatif inconnu."]
    return "ambigu", [], ["Ni indicatif ni fréquence extractibles du relevé."]


def _check_vor_ndb(item, cls, index):
    text = f"{item.get('summary') or ''} {item.get('extrait_brut') or ''}"
    freq = cls["expected"].get("freq")
    coords = extract_coord_pairs(item.get("summary") or "") or extract_coord_pairs(item.get("extrait_brut") or "")
    wanted = coords[0] if coords else None

    def found(fields):
        return {
            "freq": fields[1] if len(fields) > 1 else "",
            "coords": [fields[2], fields[3]] if len(fields) > 3 else [],
        }

    candidates = []
    for kind in ("vor", "ndb"):
        for ident, occs in index.get(kind, {}).items():
            if re.search(rf"\b{re.escape(ident)}\b", text.upper()):
                candidates.append((kind, ident, occs))
    # Préfère les candidats dont la fréquence concorde avec celle du relevé.
    if freq:
        def _freq_ok(occs):
            return any(
                o["active"] and len(o["fields"]) > 1 and o["fields"][1] == freq
                for o in occs
            )

        candidates.sort(key=lambda c: 0 if _freq_ok(c[2]) else 1)
    if not candidates:
        return "ambigu", [], ["Aucune aide radio identifiée dans le relevé."]
    kind, ident, occs = candidates[0]
    active, commented = _split_occs(occs)
    base_notes = [f"{kind.upper()} {ident}"]
    if cls["intent"] == "suppression":
        return ("a_supprimer" if active else "ok"), [_occ_view(o, found(o["fields"])) for o in occs], base_notes
    if not active:
        return "manquant", [_occ_view(o, found(o["fields"])) for o in occs], base_notes
    bad = []
    for occ in active:
        f = occ["fields"]
        ok = True
        if freq and len(f) > 1:
            ok = f[1] == freq
        if ok and wanted and len(f) > 3:
            ok = _pair_close(wanted, parse_aurora_coord(f[2]), parse_aurora_coord(f[3]))
        if not ok:
            bad.append(occ)
    if bad:
        return "a_corriger", [_occ_view(o, found(o["fields"])) for o in bad], base_notes
    return "ok", [_occ_view(o, found(o["fields"])) for o in occs], base_notes


_CHECKERS = {
    "fix": _check_fix,
    "runway": _check_runway,
    "airport": _check_airport,
    "atc": _check_atc,
    "vor_ndb": _check_vor_ndb,
}


# ---------------------------------------------------------------------------
# Repli IA (ambiguïtés seulement, sur demande explicite)
# ---------------------------------------------------------------------------


def aurora_ai_suggest(item, project_dir=None):
    """Propose une correspondance structurée pour un relevé ambigu.

    N'est appelé que si l'analyse est lancée avec use_ai. Toute erreur
    renvoie None : le verdict déterministe « ambigu » est conservé.
    """
    try:
        from airac_engine import list_candidate_models, read_gemini_api_key
        from google.genai import Client, types

        api_key = read_gemini_api_key(project_dir) if project_dir else None
        if not api_key:
            return None
        client_kwargs = {"api_key": api_key}
        if hasattr(types, "HttpOptions"):
            client_kwargs["http_options"] = types.HttpOptions(timeout=120_000)
        client = Client(**client_kwargs)
        payload = {
            "reference_aip": item.get("ref_aip", ""),
            "oaci": item.get("oaci", ""),
            "categorie": item.get("category", ""),
            "action": item.get("action", ""),
            "tag": item.get("tag", ""),
            "synthese": (item.get("summary") or "")[:800],
            "extrait": (item.get("extrait_brut") or "")[:2000],
        }
        prompt = (
            "Tu identifies l'entité d'un fichier secteur Aurora concernée par "
            "cette modification AIP. Réponds uniquement en JSON : "
            '{"entity_type": "fix|runway|airport|atc|vor_ndb|other", '
            '"intent": "creation|modification|suppression", '
            '"name": "nom du FIX ou null", "oaci": "code OACI ou null", '
            '"callsign": "indicatif ATC ou null", '
            '"freq": "fréquence MHz ou null", '
            '"bearings": [QFU en degrés] ou [], '
            '"coords": [[lat, lon] en degrés décimaux] ou [], '
            '"confidence": 0.0 à 1.0, "reason": " justification courte"}. '
            f"Données : {payload}"
        )
        for model in list_candidate_models(client)[:3]:
            try:
                response = client.models.generate_content(
                    model=model,
                    contents=[prompt],
                    config=types.GenerateContentConfig(
                        temperature=0.1,
                        response_mime_type="application/json",
                    ),
                )
                import json

                data = json.loads(response.text or "{}")
            except Exception:
                continue
            if isinstance(data, dict) and data.get("entity_type") in (
                *_CHECKERS.keys(),
                "other",
            ):
                return data
    except Exception:
        return None
    return None


def _apply_ai_suggestion(cls, suggestion):
    entity_type = suggestion.get("entity_type")
    if entity_type == "other" or entity_type not in _CHECKERS:
        return cls
    merged = dict(cls)
    merged["entity_type"] = entity_type
    merged["source"] = "ia"
    if suggestion.get("intent") in ("creation", "modification", "suppression"):
        merged["intent"] = suggestion["intent"]
    expected = dict(cls["expected"])
    coords = suggestion.get("coords") or []
    norm_coords = []
    for pair in coords:
        try:
            norm_coords.append([float(pair[0]), float(pair[1])])
        except Exception:
            continue
    if norm_coords:
        expected["coords"] = norm_coords
    bearings = suggestion.get("bearings") or []
    if bearings:
        try:
            expected["bearings"] = [int(b) % 360 for b in bearings]
        except Exception:
            pass
    if suggestion.get("freq"):
        expected["freq"] = str(suggestion["freq"])
    merged["expected"] = expected
    key = dict(cls["key"])
    if suggestion.get("name"):
        key["name"] = str(suggestion["name"]).upper()
    if suggestion.get("oaci"):
        key["oaci"] = str(suggestion["oaci"]).upper()
    if suggestion.get("callsign"):
        key["callsign"] = str(suggestion["callsign"]).upper()
    merged["key"] = key
    merged["confidence"] = "medium"
    return merged


# ---------------------------------------------------------------------------
# Analyse complète
# ---------------------------------------------------------------------------


def _entity_label(cls):
    key = cls["key"]
    entity_type = cls["entity_type"]
    if entity_type == "fix":
        return key.get("name") or "FIX"
    if entity_type in ("runway", "airport"):
        return key.get("oaci") or entity_type
    if entity_type == "atc":
        return key.get("callsign") or "Position ATC"
    if entity_type == "vor_ndb":
        return "Aide radio"
    return "Hors périmètre v1"


def analyze_items(items, index, project_dir=None, use_ai=False, max_ai_calls=15):
    """Vérifie les items cochés contre l'index. Retourne résultats + compteurs."""
    results = []
    summary = {verdict: 0 for verdict in VERDICTS}
    summary["total"] = 0
    ai_calls = 0
    for item in items:
        cls = classify_item(item, index)
        if (
            use_ai
            and ai_calls < max_ai_calls
            and (cls["confidence"] == "low" or cls["entity_type"] == "autre")
        ):
            ai_calls += 1
            suggestion = aurora_ai_suggest(item, project_dir)
            if suggestion:
                cls = _apply_ai_suggestion(cls, suggestion)
        checker = _CHECKERS.get(cls["entity_type"])
        if checker is None:
            verdict, occurrences, notes = "hors_perimetre", [], list(cls["notes"])
        else:
            verdict, occurrences, notes = checker(item, cls, index)
        summary[verdict] = summary.get(verdict, 0) + 1
        summary["total"] += 1
        results.append(
            {
                "uid": item.get("uid"),
                "ref_aip": item.get("ref_aip") or "",
                "oaci": item.get("oaci") or "",
                "category": item.get("category") or "",
                "action": item.get("action") or "",
                "tag": item.get("tag") or "",
                "summary": (item.get("summary") or "")[:300],
                "entity_type": cls["entity_type"],
                "entity": _entity_label(cls),
                "intent": cls["intent"],
                "confidence": cls["confidence"],
                "source": cls.get("source", "deterministe"),
                "expected": cls["expected"],
                "verdict": verdict,
                "occurrences": occurrences[:20],
                "notes": notes,
            }
        )
    return {"results": results, "summary": summary}
