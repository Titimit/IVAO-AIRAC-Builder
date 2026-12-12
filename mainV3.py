from bisect import bisect_right
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
import pymupdf

try:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
except ImportError:
    sys.exit("Bibliothèque 'openpyxl' manquante. Lance : pip install openpyxl")

try:
    from google import genai
    from google.genai import types
    from pydantic import BaseModel
except ImportError:
    sys.exit("Bibliothèque 'google-genai' manquante. Lance : pip install google-genai")


# Caractères de contrôle invisibles interdits par Excel (.xlsx)
ILLEGAL_XLSX_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def xls_safe(val):
    if isinstance(val, str):
        return ILLEGAL_XLSX_RE.sub(" ", val)[:32000]
    return val


def safe_append(ws, row: list):
    ws.append([xls_safe(v) for v in row])

# =============================================================================
# 1. CONFIGURATION CLÉ API GEMINI & SYNTHÈSE IA PAR LOTS
# =============================================================================

BATCH_SIZE = 20  # Nombre de blocs résumés en un seul appel API


class BlockAISummary(BaseModel):
    id: int
    synthese: str
    nature: str
    importance: str  # "Important", "À vérifier" ou "Routine"


SYSTEM_PROMPT = """Tu es un expert en information aéronautique française (SIA / AIP France) et opérations ATC pour le réseau IVAO France (mise à jour des fichiers secteurs du logiciel radar Aurora).

On te fournit une liste de blocs extraits d'un amendement AIRAC du SIA (pages GEN, ENR ou AD texte).
Attention : un amendement AIP montre le NOUVEL état en vigueur de la ligne ou de la case (ou signale une suppression avec 'flèche ←'), sans afficher l'ancienne valeur.

Règles impératives pour chaque bloc :
1. 'synthese' (en français, 1 à 2 phrases courtes et très concrètes) :
   - Commence directement par l'élément concerné (ex: "SIV NICE partie 1 :", "Zone LF R 45 :", "Point KANIG :", "Organismes militaires (EMAAE) :").
   - Indique les valeurs clés visibles à vérifier dans Aurora : fréquences (ex: 120.855), indicatifs radio, limites verticales (SFC / FL115), horaires, identifiants de points/routes/NAVAID ou codes OACI.
   - S'il y a une longue liste de coordonnées GPS, ne les recopie pas : mentionne simplement "(limites latérales / coordonnées présentes)".
   - NE DEVINE JAMAIS l'ancienne valeur qui a été remplacée. N'invente aucune donnée absente de l'extrait.
2. 'nature' (catégorie courte) :
   Choisis un libellé précis comme : "Fréquence / Espace ATS", "Zone P / R / D", "Activité aérienne (ENR 5.5)", "Route ATS", "Point de report", "Aide radionavigation", "Données aérodrome", "Index aérodromes", "Administratif / Éditorial", "Faune / Obstacles".
3. 'importance' (impact pour le contrôle ATC / logiciel Aurora sur IVAO) :
   - "Important" : fréquences, indicatifs, création/suppression/limites d'espaces (FIR, UIR, TMA, CTR, SIV) ou de zones P/R/D/activités, points de report, routes ATS, aides radionavigation, pistes ou données opérationnelles d'aérodrome.
   - "Routine" : purement administratif (adresses postales, téléphones, mails, dépôt plans de vol BRIA/SOFIA, changement de nom d'organisme ou ministère ex: EMAAE, zones oiseaux/rapaces ENR 5.6, obstacles grues/éoliennes ENR 5.4, simple mise en forme).
   - "À vérifier" : cas intermédiaire ou ambigu pouvant avoir un impact indirect.
"""


def get_gemini_api_key(project_dir: Path) -> str:
    """Lit la clé API depuis .env ou la demande une seule fois dans le terminal."""
    env_file = project_dir / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("GEMINI_API_KEY="):
                key = line.split("=", 1)[1].strip().strip('"').strip("'")
                if key:
                    return key

    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        return env_key

    print("\n" + "=" * 65)
    print("CONFIGURATION INITIALE — CLÉ API GOOGLE GEMINI")
    print("Crée une clé gratuite sur : https://aistudio.google.com/apikey")
    print("=" * 65)
    key = input("Colle ta clé API Gemini ici (ou Entrée pour générer l'Excel sans IA) : ").strip()
    if key:
        env_file.write_text(f"GEMINI_API_KEY={key}\n", encoding="utf-8")
        print(f"-> Clé sauvegardée dans {env_file.name} (tu n'auras plus à la ressaisir).\n")
    return key


def list_candidate_models(client) -> list[str]:
    """Détecte automatiquement les modèles Gemini texte disponibles sur ta clé API."""
    candidates = []
    try:
        for m in client.models.list():
            name = (m.name or "").removeprefix("models/")
            actions = getattr(m, "supported_actions", None) or getattr(m, "supported_generation_methods", None) or []
            if actions and "generateContent" not in actions:
                continue
            low = name.lower()
            if not low.startswith("gemini-"):
                continue
            if any(bad in low for bad in ("image", "tts", "audio", "live", "embedding", "robotics", "computer", "veo", "learnlm")):
                continue
            candidates.append(name)
    except Exception as err:
        print(f"-> Impossible de lister les modèles ({err}), utilisation des noms par défaut.")

    if not candidates:
        return ["gemini-flash-latest", "gemini-2.5-flash-lite", "gemini-2.0-flash"]

    def score(name: str):
        low = name.lower()
        is_flash = "flash" in low
        is_latest = "latest" in low
        is_preview = "preview" in low or "exp" in low
        is_lite = "lite" in low
        m_ver = re.search(r"gemini-(\d+)(?:\.(\d+))?", low)
        ver = (int(m_ver.group(1)), int(m_ver.group(2) or 0)) if m_ver else (0, 0)
        return (
            1 if is_flash else 0,
            1 if is_latest else 0,
            ver,
            0 if is_preview else 1,
            0 if is_lite else 1,
        )

    candidates.sort(key=score, reverse=True)
    return candidates


def compact_extract_for_ai(text: str, max_len: int = 1400) -> str:
    clean = " ".join(text.split())
    if len(clean) <= max_len:
        return clean
    return f"{clean[:750]} ... [coordonnées intermédiaires tronquées] ... {clean[-550:]}"


def row_cache_key(row: dict) -> str:
    raw = f"{row['ref_aip']}|{row['action']}|{row['extrait_brut']}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def enrich_text_rows_with_ai(text_rows: list[dict], project_dir: Path):
    """Remplit la synthèse IA, précise la nature et ajuste l'importance des blocs GEN/ENR/AD."""
    targets = [r for r in text_rows if r["synthese_ia"].startswith("[En attente")]
    if not targets:
        return

    api_key = get_gemini_api_key(project_dir)
    if not api_key:
        print("-> Mode sans IA : les extraits bruts restent disponibles dans l'onglet 3.")
        return

    cache_path = project_dir / "cache_ia_airac.json"
    cache = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    todo = []
    for r in targets:
        ck = row_cache_key(r)
        if ck in cache:
            cached = cache[ck]
            r["synthese_ia"] = cached["synthese"]
            r["nature"] = cached.get("nature") or r["nature"]
            if cached.get("importance") in {"Important", "À vérifier", "Routine"}:
                r["importance"] = cached["importance"]
        else:
            todo.append((ck, r))

    already_cached = len(targets) - len(todo)
    if already_cached:
        print(f"-> Cache IA : {already_cached} bloc(s) récupéré(s) instantanément.")
    if not todo:
        return

    client = genai.Client(api_key=api_key)
    models_queue = list_candidate_models(client)
    model_idx = 0
    total_batches = (len(todo) + BATCH_SIZE - 1) // BATCH_SIZE
    print(f"-> Modèles détectés : {', '.join(models_queue[:5])}")
    print(f"-> Synthèse Gemini ({models_queue[model_idx]}) : {len(todo)} bloc(s) à résumer en {total_batches} lot(s)...")

    for b_idx in range(total_batches):
        batch = todo[b_idx * BATCH_SIZE : (b_idx + 1) * BATCH_SIZE]
        payload = []
        for local_id, (_, r) in enumerate(batch, start=1):
            payload.append({
                "id": local_id,
                "reference_aip": r["ref_aip"],
                "oaci": r["oaci"],
                "marqueur": r["action"],
                "extrait": compact_extract_for_ai(r["extrait_brut"]),
            })

        prompt = (
            "Voici un lot de blocs modifiés extraits du PDF de l'amendement AIRAC. "
            "Produis un résumé opérationnel pour chaque 'id' :\n"
            + json.dumps(payload, ensure_ascii=False, indent=2)
        )

        success = False
        attempt = 0
        while attempt < 5 and model_idx < len(models_queue):
            current_model = models_queue[model_idx]
            try:
                t0 = time.time()
                resp = client.models.generate_content(
                    model=current_model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_PROMPT,
                        temperature=0.1,
                        response_mime_type="application/json",
                        response_schema=list[BlockAISummary],
                    ),
                )
                items = json.loads(resp.text or "[]")
                by_id = {item["id"]: item for item in items if isinstance(item, dict) and "id" in item}

                for local_id, (ck, r) in enumerate(batch, start=1):
                    res = by_id.get(local_id)
                    if not res:
                        continue
                    syn = res.get("synthese", "").strip()
                    nat = res.get("nature", "").strip()
                    imp = res.get("importance", "").strip()
                    if syn:
                        r["synthese_ia"] = syn
                        if nat:
                            r["nature"] = nat
                        if imp in {"Important", "À vérifier", "Routine"}:
                            r["importance"] = imp
                        cache[ck] = {"synthese": r["synthese_ia"], "nature": r["nature"], "importance": r["importance"]}

                cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
                elapsed = time.time() - t0
                print(f"   Lot {b_idx + 1}/{total_batches} terminé avec {current_model} ({len(batch)} blocs, {elapsed:.1f}s)")
                success = True

                if b_idx + 1 < total_batches and elapsed < 6.0:
                    time.sleep(6.0 - elapsed)
                break

            except Exception as err:
                msg = str(err)
                if "404" in msg or "NOT_FOUND" in msg or "no longer available" in msg.lower():
                    model_idx += 1
                    if model_idx < len(models_queue):
                        print(f"   [Modèle {current_model} indisponible] Bascule automatique vers {models_queue[model_idx]}...")
                        continue
                    print("   [Erreur] Aucun modèle Gemini disponible n'a accepté la requête.")
                    break
                elif "429" in msg or "RESOURCE_EXHAUSTED" in msg or "quota" in msg.lower():
                    attempt += 1
                    wait_s = 25 * attempt
                    print(f"   [Pause quota gratuit] Attente de {wait_s}s avant reprise du lot {b_idx + 1}...")
                    time.sleep(wait_s)
                else:
                    print(f"   [Avertissement IA lot {b_idx + 1} sur {current_model}] {msg[:180]}")
                    break

        if not success:
            print(f"   -> Lot {b_idx + 1} non résumé (l'extrait brut reste conservé dans l'Excel).")

# =============================================================================
# 2. SÉLECTION DU PDF & RÈGLES MÉTIER ATC / AURORA
# =============================================================================

def select_pdfs() -> list[Path]:
    if len(sys.argv) > 1:
        return [Path(sys.argv[1])]

    folder = Path(__file__).parent
    pdfs = sorted(
        p for p in folder.glob("*.pdf")
        if not p.name.lower().startswith(("controle_", "3_controle"))
    )
    if not pdfs:
        sys.exit(f"Aucun fichier PDF trouvé dans {folder}.")
    if len(pdfs) == 1 or not sys.stdin.isatty():
        return pdfs

    print("Plusieurs PDF détectés dans le dossier :")
    for idx, p in enumerate(pdfs, start=1):
        size_mb = p.stat().st_size / (1024 * 1024)
        print(f"  [{idx}] {p.name} ({size_mb:.1f} Mo)")
    print("  [A] Analyser tous les PDF l'un après l'autre")
    choice = input("Ton choix (numéro ou Entrée pour [1]) : ").strip().upper()

    if choice == "A":
        return pdfs
    if choice.isdigit() and 1 <= int(choice) <= len(pdfs):
        return [pdfs[int(choice) - 1]]
    return [pdfs[0]]


def norm_ref(ref: str) -> str:
    s = " ".join(ILLEGAL_XLSX_RE.sub(" ", ref).upper().split())
    return re.sub(r"\s*-\s*", "-", s)


def get_chapter(ref: str) -> str:
    r = norm_ref(ref)
    m_ad2 = re.match(r"^(AD\s+2\s+LF[A-Z]{2})\b", r)
    if m_ad2:
        return m_ad2.group(1)
    m = re.match(r"^((?:GEN|ENR|AD)\s+\d+(?:\.\d+)?)", r)
    return m.group(1) if m else (r.split()[0] if r else "AUTRE")


def is_ad2_chart_ref(ref: str) -> bool:
    r = norm_ref(ref)
    if not re.match(r"^AD\s+2\s+LF[A-Z]{2}\b", r):
        return False
    if re.match(r"^AD\s+2\s+LF[A-Z]{2}(?:\.\d+)?-\d+$", r):
        return False
    return len(r.split()) >= 4


def clean_chg_note(raw_chg: str) -> str:
    s = ILLEGAL_XLSX_RE.sub(" ", raw_chg)
    s = re.sub(r"^.*?AMDT\s+\d+/\d+\s*CHG\s*:\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*(?:\||©).*$", "", s)
    return " ".join(s.split()).strip().rstrip(".")


def classify_chart_change(action: str, note: str, chart_name: str) -> tuple[str, str]:
    if action == "Supprimée (NIL)":
        return "Suppression de carte / procédure", "Important"
    if action == "Nouvelle" or re.search(r"1[èe]re\s+[ée]dition|1st\s+edition", note, re.I):
        return "Nouvelle carte / procédure", "Important"

    tokens = [
        t.strip(" .:;()").lower()
        for t in re.split(r"[,;/+]|\bet\b|\band\b", note, flags=re.I)
        if t.strip(" .:;()")
    ]
    routine_words = {
        "var", "variation magnétique", "magnetic variation",
        "normalisation", "standardization", "mise en forme", "éditorial", "editorial",
    }
    if tokens and all(t in routine_words for t in tokens):
        return "Routine (VAR / présentation)", "Routine"

    low = f"{note} {chart_name}".lower()
    natures = []
    important = False

    if re.search(r"\bfreq|fréquence", low):
        natures.append("Fréquence")
        important = True
    if re.search(r"\bsid\b|\bstar\b|création|suppression|renommage|\bina\b|\bfna\b|\bsdf\b|procédure", low):
        natures.append("Procédure / Repère")
        important = True
    if re.search(r"\bhldg\b|attente", low):
        natures.append("Attente (HLDG)")
        important = True
    if re.search(r"\bmsa\b", low):
        natures.append("MSA")
        important = True
    if re.search(r"\bqfu\b|orientation|\btkof\b", note.lower()):
        natures.append("Piste / TKOF")
        important = True
    if re.search(r"\bpostes?\b|\bprkg\b|parking|stationnement|\btwy\b|taxiway", low):
        natures.append("Sol / Stationnement")
        important = True
    if re.search(r"\bzone\b|\bctr\b|\btma\b|\bsiv\b|\brso\b", note.lower()):
        natures.append("Espace aérien")
        important = True
    if re.search(r"\bmnm\b|\boch\b|\boca\b", note.lower()):
        natures.append("Minima (MNM/OCH)")
    if re.search(r"\brévision\b|\brevision\b", note.lower()) and not natures:
        natures.append("Mise à jour générale (Révision)")

    if natures:
        imp = "Important" if important else "À vérifier"
        return " + ".join(natures), imp

    return "Donnée carte (à préciser)", "À vérifier"


def classify_text_section(ref: str, has_markers: bool, statut: str) -> tuple[str, str]:
    r = norm_ref(ref)
    if statut == "MODIFICATION_PAGE" and not has_markers:
        return "Pagination probable (sans marqueur)", "Pagination"

    rules = [
        (("GEN 2.5", "ENR 4.1"), "Aides radionavigation (NAVAID)", "Important"),
        (("ENR 4.4",), "Points de report / Repères", "Important"),
        (("ENR 2.1", "ENR 2.2"), "Espaces aériens & Fréquences ATS", "Important"),
        (("ENR 3.1", "ENR 3.2", "ENR 3.3"), "Routes ATS & Itinéraires", "Important"),
        (("ENR 5.1", "ENR 5.2", "ENR 5.3", "ENR 5.5"), "Zones P / R / D & Activités", "Important"),
        (("AD 2",), "Données aérodrome (AD 2 texte)", "Important"),
        (("GEN 3.3", "GEN 3.4"), "Services ATS / Télécoms", "À vérifier"),
        (("AD 1.3", "AD 1.6", "AD 1.7"), "Index / Statut aérodromes", "À vérifier"),
        (("ENR 5.7",), "Zones diverses (ENR 5.7)", "À vérifier"),
        (("ENR 5.4",), "Obstacles à la navigation", "Routine"),
        (("ENR 5.6",), "Zones faune / oiseaux", "Routine"),
        (("GEN 1.", "GEN 2.1", "GEN 2.4", "GEN 3.1", "GEN 3.2", "GEN 4.",
          "ENR 1.1", "ENR 1.9", "ENR 1.10", "ENR 1.11", "AD 1.1", "AD 1.2"), "Administratif / Procédures générales", "Routine"),
    ]
    for prefixes, nature, imp in rules:
        if r.startswith(prefixes):
            return nature, imp
    return "Autre section AIP", "À vérifier"


# =============================================================================
# 3. LECTURE DU BULLETIN (PAGES 1 À ~11)
# =============================================================================

IGNORE_BULLETIN_TEXT = (
    "BULLETIN DE MISE", "AIP AMENDMENT", "AIRAC FRANCE", "DATE DE MISE",
    "PAGE A INSERER", "PAGE A SUPPRIMER", "PAGE TO BE", "SERVICE DE L'INFORMATION",
    "CS 90048", "SIA-QUALITE", "SIA LA REFERENCE", "PAGE LAISSEE INTENTIONNELLEMENT",
    "INTENTIONALLY LEFT BLANK",
)

CHART_CONT_TOKENS = re.compile(
    r"\b(RWY\d*|ILS|LOC|RNP|VOR|NDB|DME|TACAN|RNAV|CONV|GNSS|FNA|INA|VPT|MVL|IAC|SID|STAR|ADC|APDC|GMC|DATA|COM|PATC|VAC|\d+)\b",
    re.I,
)


def parse_bulletin(doc):
    p1_text = ILLEGAL_XLSX_RE.sub(" ", doc[0].get_text("text"))
    m_cycle = re.search(r"NR\s+(\d{1,2})\s*/\s*(\d{4})", p1_text)
    cycle_num = int(m_cycle.group(1)) if m_cycle else 0
    cycle_year = int(m_cycle.group(2)) if m_cycle else 2026
    short_cycle = f"{cycle_num:02d}/{str(cycle_year)[-2:]}" if cycle_num else ""
    amdt_tag = f"A-{cycle_year}-{cycle_num:02d}" if cycle_num else ""

    m_eff = re.search(r"(?:IMPLEMENTATION DATE|MISE EN VIGUEUR)\s*[:/]?\s*(\d{1,2}\s+[A-Z]{3,4}\s+\d{4})", p1_text)
    eff_date = m_eff.group(1) if m_eff else ""

    entries = []
    oaci_names = {}
    pending_ad_name = ""
    last_bulletin_page = 1

    for pno in range(min(18, len(doc))):
        page = doc[pno]
        top_band = page.get_text("text", clip=pymupdf.Rect(0, 0, page.rect.width, 45))
        if pno > 0 and re.search(r"\b(GEN|ENR|AD)\s+\d", top_band):
            break

        header_y = 0
        raw_lines = []
        for b in page.get_text("dict", sort=True)["blocks"]:
            if b["type"] != 0:
                continue
            for line in b["lines"]:
                txt = ILLEGAL_XLSX_RE.sub(" ", "".join(s["text"] for s in line["spans"])).strip()
                if not txt:
                    continue
                x0, y0, x1, y1 = line["bbox"]
                up = txt.upper()
                if "PAGE TO BE" in up or "PAGE A INSERER" in up:
                    header_y = max(header_y, y1)
                    continue
                if y0 > 780 or any(tok in up for tok in IGNORE_BULLETIN_TEXT):
                    continue
                if up == "DATE" and y0 < 245:
                    continue
                raw_lines.append((y0, x0, txt))

        if not raw_lines and pno > 0:
            continue

        raw_lines = [item for item in raw_lines if item[0] > header_y + 2]
        if raw_lines:
            last_bulletin_page = pno + 1
        raw_lines.sort(key=lambda t: (t[0], t[1]))

        rows = []
        for y0, x0, txt in raw_lines:
            if not rows or abs(y0 - rows[-1]["y"]) > 4.5:
                rows.append({"y": y0, "ins_ref": [], "ins_date": [], "sup_ref": [], "sup_date": []})
            row = rows[-1]
            if x0 < 252:
                row["ins_ref"].append(txt)
            elif x0 < 312:
                row["ins_date"].append(txt)
            elif x0 < 510:
                row["sup_ref"].append(txt)
            else:
                row["sup_date"].append(txt)

        for r in rows:
            ins_ref = " ".join(r["ins_ref"]).strip()
            ins_date = " ".join(r["ins_date"]).strip()
            sup_ref = " ".join(r["sup_ref"]).strip()
            sup_date = " ".join(r["sup_date"]).strip()

            if ins_ref.upper() in {"GEN", "ENR", "AD", "AD 2", "AD 3"} and not ins_date and not sup_ref:
                continue

            if not ins_date and not sup_date and "NIL" not in (ins_ref.upper(), sup_ref.upper()):
                if ins_ref and not sup_ref and not re.match(r"^(GEN|ENR|AD)\b", ins_ref, re.I) and not CHART_CONT_TOKENS.search(ins_ref):
                    pending_ad_name = ins_ref.strip()
                    continue
                if entries:
                    if ins_ref and not re.match(r"^(GEN|ENR|AD|NIL)\b", ins_ref, re.I):
                        entries[-1]["page_inserer"] = norm_ref(f"{entries[-1]['page_inserer']} {ins_ref}")
                        entries[-1]["ref"] = entries[-1]["page_inserer"]
                    if sup_ref and not re.match(r"^(GEN|ENR|AD|NIL)\b", sup_ref, re.I):
                        entries[-1]["page_supprimer"] = norm_ref(f"{entries[-1]['page_supprimer']} {sup_ref}")
                        if entries[-1]["statut"] == "SUPPRESSION_PAGE":
                            entries[-1]["ref"] = entries[-1]["page_supprimer"]
                    entries[-1]["is_chart"] = is_ad2_chart_ref(entries[-1]["ref"])
                continue

            if not ins_ref and not sup_ref:
                continue

            if not eff_date and ins_date and ins_date.upper() != "P.D.":
                eff_date = ins_date

            if ins_ref.upper() == "NIL":
                statut = "SUPPRESSION_PAGE"
                main_ref = norm_ref(sup_ref)
            elif sup_ref.upper() == "NIL":
                statut = "NOUVELLE_PAGE"
                main_ref = norm_ref(ins_ref)
            else:
                statut = "MODIFICATION_PAGE"
                main_ref = norm_ref(ins_ref)

            m_oaci = re.search(r"\b(LF[A-Z]{2})\b", main_ref)
            oaci = m_oaci.group(1) if m_oaci else ""
            if oaci and pending_ad_name and oaci not in oaci_names:
                oaci_names[oaci] = pending_ad_name

            entries.append({
                "page_bulletin": pno + 1,
                "statut": statut,
                "ref": main_ref,
                "oaci": oaci,
                "is_chart": is_ad2_chart_ref(main_ref),
                "page_inserer": norm_ref(ins_ref),
                "page_supprimer": norm_ref(sup_ref),
            })

    meta = {
        "cycle_num": cycle_num,
        "cycle_year": cycle_year,
        "full_cycle": f"{cycle_num:02d}/{cycle_year}" if cycle_num else "INCONNU",
        "short_cycle": short_cycle,
        "eff_date": eff_date,
        "amdt_tag": amdt_tag,
        "bulletin_end_page": last_bulletin_page,
        "oaci_names": oaci_names,
    }
    return meta, entries


# =============================================================================
# 4. EXTRACTION DES PAGES DU PDF (CARTES + TEXTES/TABLEAUX)
# =============================================================================

AIP_REF_RE = re.compile(
    r"\b((?:GEN|ENR)\s+\d+\.\d+\s*-\s*\d+|AD\s+\d+(?:\.\d+)?(?:\s*-\s*\d+|\s+LF[A-Z]{2}[^\n]*))"
)


def get_page_info(page):
    rect = page.rect
    top_txt = ILLEGAL_XLSX_RE.sub(" ", page.get_text("text", clip=pymupdf.Rect(0, 0, rect.width, 55)))
    bot_txt = ILLEGAL_XLSX_RE.sub(" ", page.get_text("text", clip=pymupdf.Rect(0, rect.height - 75, rect.width, rect.height)))
    full_txt = ILLEGAL_XLSX_RE.sub(" ", page.get_text("text"))

    aip_ref = ""
    for zone in (top_txt, bot_txt, full_txt):
        m = AIP_REF_RE.search(zone)
        if m:
            aip_ref = norm_ref(m.group(1))
            break

    m_ad2 = re.search(r"\bAD\s+2\s+(LF[A-Z]{2})\b", full_txt)
    if m_ad2:
        oaci = m_ad2.group(1)
    else:
        all_oaci = re.findall(r"\b(LF[A-Z]{2})\b", full_txt)
        oaci = Counter(all_oaci).most_common(1)[0][0] if all_oaci else ""

    chart_hint = ""
    if m_ad2:
        m_chart = re.search(r"\bAD\s+2\s+LF[A-Z]{2}\s+([^\n©]+)", full_txt)
        if m_chart:
            chart_hint = norm_ref(f"AD 2 {oaci} {m_chart.group(1)}")

    m_tag = re.search(r"~~~eaip-amdt~~~(A-\d{4}-\d{2})", full_txt)
    page_tag = m_tag.group(1) if m_tag else ""

    return aip_ref, chart_hint, oaci, page_tag, full_txt


def detect_markers(page):
    markers = []
    pw, ph = page.rect.width, page.rect.height

    for b in page.get_text("dict")["blocks"]:
        if b["type"] != 0:
            continue
        for line in b["lines"]:
            for s in line["spans"]:
                txt = s["text"]
                if "←" in txt or "→" in txt or (
                    "Symbol" in s["font"] and any(ord(c) in (0x2190, 0x2192, 0xF0AC, 0xF0AE) for c in txt)
                ):
                    markers.append({"rect": pymupdf.Rect(s["bbox"]), "kind": "flèche ←"})

    for d in page.get_drawings():
        r = d["rect"]
        in_margin = (r.x0 <= 65) or (290 <= r.x0 <= 322) or (r.x0 >= pw - 65)
        if not in_margin or r.height < 4.0 or r.height > ph * 0.90:
            continue
        fill = d.get("fill")
        stroke = d.get("color")
        is_dark_fill = fill is not None and len(fill) >= 3 and max(fill[:3]) < 0.35
        is_dark_stroke = stroke is not None and len(stroke) >= 3 and max(stroke[:3]) < 0.35
        if (0.8 <= r.width <= 3.8 and is_dark_fill) or (
            r.width <= 1.2 and (d.get("width") or 0) >= 1.0 and is_dark_stroke
        ):
            markers.append({"rect": r, "kind": "barre"})

    return markers


def get_table_grid(page):
    h_ys, v_xs = [], []
    for d in page.get_drawings():
        r = d["rect"]
        if r.height <= 1.5 and r.width >= 90 and 45 < r.y0 < page.rect.height - 35:
            h_ys.append(round((r.y0 + r.y1) / 2, 1))
        elif r.width <= 0.7 and r.height >= 12 and r.x0 > 52:
            v_xs.append(round((r.x0 + r.x1) / 2, 1))

    def cluster(vals, tol=3.0):
        out = []
        for v in sorted(vals):
            if not out or abs(v - out[-1]) > tol:
                out.append(v)
        return out

    return cluster(h_ys), cluster(v_xs)


def extract_table_blocks(page, markers, h_rules, v_rules):
    spans = []
    for b in page.get_text("dict", sort=True)["blocks"]:
        if b["type"] != 0:
            continue
        for line in b["lines"]:
            txt = ILLEGAL_XLSX_RE.sub(" ", "".join(s["text"] for s in line["spans"])).strip()
            if txt and 45 < line["bbox"][1] < page.rect.height - 35:
                spans.append((pymupdf.Rect(line["bbox"]), txt))

    row_intervals = {}
    for m in markers:
        mr = m["rect"]
        above = [y for y in h_rules if y <= mr.y0 + 3.0]
        below = [y for y in h_rules if y >= mr.y1 - 3.0]
        if above and below and (below[0] - above[-1]) <= 260:
            ry0, ry1 = above[-1], below[0]
        else:
            ry0, ry1 = mr.y0 - 3, mr.y1 + 3
        key = (round(ry0, 1), round(ry1, 1))
        row_intervals.setdefault(key, set()).add(m["kind"])

    formatted_rows = []
    for (ry0, ry1), kinds in sorted(row_intervals.items()):
        row_spans = [(r, t) for r, t in spans if r.y1 > ry0 + 1 and r.y0 < ry1 - 1 and t not in {"←", "→"}]
        if not row_spans:
            continue

        if len(v_rules) >= 2:
            cols = defaultdict(list)
            for r, t in row_spans:
                col_idx = bisect_right(v_rules, (r.x0 + r.x1) / 2)
                cols[col_idx].append((r.y0, r.x0, t))
            cells = [" ".join(t for _, _, t in sorted(cols[idx])) for idx in sorted(cols)]
            row_text = " | ".join(c for c in cells if c)
            nb_lines = max(len(v) for v in cols.values())
        else:
            row_spans.sort(key=lambda x: (round(x[0].y0 / 3), x[0].x0))
            row_text = " ".join(t for _, t in row_spans)
            nb_lines = len(row_spans)

        box = pymupdf.Rect(55, ry0, page.rect.width - 30, ry1)
        formatted_rows.append({
            "ry0": ry0, "ry1": ry1, "kinds": kinds,
            "text": row_text, "nb_lines": nb_lines, "bbox": box,
        })

    blocks = []
    for row in formatted_rows:
        if (
            blocks
            and row["nb_lines"] <= 2
            and blocks[-1]["last_nb_lines"] <= 2
            and (row["ry0"] - blocks[-1]["ry1"]) <= 6.0
            and len(blocks[-1]["rows"]) < 20
        ):
            blocks[-1]["rows"].append(row["text"])
            blocks[-1]["kinds"] |= row["kinds"]
            blocks[-1]["ry1"] = row["ry1"]
            blocks[-1]["bbox"].include_rect(row["bbox"])
        else:
            blocks.append({
                "rows": [row["text"]],
                "kinds": set(row["kinds"]),
                "ry1": row["ry1"],
                "last_nb_lines": row["nb_lines"],
                "bbox": pymupdf.Rect(row["bbox"]),
            })

    return [
        {"motif": " + ".join(sorted(b["kinds"])), "texte": "\n".join(b["rows"]), "bbox": b["bbox"]}
        for b in blocks
    ]


def extract_prose_blocks(page, markers):
    lines = []
    for b in page.get_text("dict", sort=True)["blocks"]:
        if b["type"] != 0:
            continue
        for line in b["lines"]:
            spans = [s for s in line["spans"] if s["text"].strip() and s["text"].strip() not in {"←", "→"}]
            if not spans:
                continue
            y0 = line["bbox"][1]
            if y0 < 45 or y0 > page.rect.height - 35:
                continue
            txt = ILLEGAL_XLSX_RE.sub(" ", "".join(s["text"] for s in spans)).strip()
            if not txt:
                continue
            is_bold = any("Bold" in s["font"] or (s["flags"] & 16) for s in spans)
            lines.append({"bbox": pymupdf.Rect(line["bbox"]), "text": txt, "bold": is_bold})

    bands = []
    for m in sorted(markers, key=lambda x: (0 if x["rect"].x0 < 290 else 1, x["rect"].y0)):
        mr = m["rect"]
        col_side = "FR" if mr.x0 < 290 else "EN"
        pad = 14.0 if "flèche" in m["kind"] else 3.0
        y0, y1 = mr.y0 - pad, mr.y1 + pad
        if bands and bands[-1]["side"] == col_side and y0 <= bands[-1]["y1"] + 8.0:
            bands[-1]["y1"] = max(bands[-1]["y1"], y1)
            bands[-1]["kinds"].add(m["kind"])
            bands[-1]["m_rect"].include_rect(mr)
        else:
            bands.append({"side": col_side, "y0": y0, "y1": y1, "kinds": {m["kind"]}, "m_rect": pymupdf.Rect(mr)})

    fr_bands = [b for b in bands if b["side"] == "FR"]
    filtered_bands = list(fr_bands)
    for b in bands:
        if b["side"] == "EN":
            overlaps_fr = any(min(b["y1"], fb["y1"]) - max(b["y0"], fb["y0"]) > 4.0 for fb in fr_bands)
            if not overlaps_fr:
                filtered_bands.append(b)
    filtered_bands.sort(key=lambda b: b["y0"])

    blocks = []
    for band in filtered_bands:
        col_lines = [
            ln for ln in lines
            if (ln["bbox"].x0 < 305 if band["side"] == "FR" else ln["bbox"].x0 >= 305)
        ]
        hit_lines = [ln for ln in col_lines if ln["bbox"].y1 >= band["y0"] and ln["bbox"].y0 <= band["y1"]]
        if not hit_lines:
            hit_lines = [ln for ln in lines if ln["bbox"].y1 >= band["y0"] and ln["bbox"].y0 <= band["y1"]]

        headings = [ln["text"] for ln in col_lines if ln["bold"] and ln["bbox"].y1 <= band["y0"]]
        heading_ctx = f"[{headings[-1]}] " if headings else ""
        lang_tag = "[EN seul] " if band["side"] == "EN" else ""

        if hit_lines:
            box = pymupdf.Rect(hit_lines[0]["bbox"])
            for ln in hit_lines[1:]:
                box.include_rect(ln["bbox"])
            body = " ".join(ln["text"] for ln in hit_lines)
        else:
            box = band["m_rect"]
            body = "(Élément supprimé à cet emplacement)"

        blocks.append({
            "motif": " + ".join(sorted(band["kinds"])),
            "texte": f"{lang_tag}{heading_ctx}{body}".strip(),
            "bbox": box,
        })

    return blocks


# =============================================================================
# 5. MISE EN FORME DU FICHIER EXCEL (.XLSX) EN 3 ONGLETS
# =============================================================================

HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
SUB_FILL = PatternFill("solid", fgColor="D9E1F2")
SUB_FONT = Font(name="Calibri", size=11, bold=True, color="1F4E78")
BODY_FONT = Font(name="Calibri", size=10)
BOLD_FONT = Font(name="Calibri", size=10, bold=True)

BADGE_STYLES = {
    "Important": (PatternFill("solid", fgColor="FCE4D6"), Font(name="Calibri", size=10, bold=True, color="C00000")),
    "À vérifier": (PatternFill("solid", fgColor="FFF2CC"), Font(name="Calibri", size=10, bold=True, color="806000")),
    "Routine": (PatternFill("solid", fgColor="E2EFDA"), Font(name="Calibri", size=10, bold=False, color="375623")),
    "Pagination": (PatternFill("solid", fgColor="EDEDED"), Font(name="Calibri", size=10, italic=True, color="7F7F7F")),
    "Supprimée (NIL)": (PatternFill("solid", fgColor="F8CBAD"), Font(name="Calibri", size=10, bold=True, color="9C0006")),
    "Nouvelle": (PatternFill("solid", fgColor="DDEBF7"), Font(name="Calibri", size=10, bold=True, color="1F4E78")),
}

THIN_BORDER = Border(
    left=Side(style="thin", color="D9D9D9"),
    right=Side(style="thin", color="D9D9D9"),
    top=Side(style="thin", color="D9D9D9"),
    bottom=Side(style="thin", color="D9D9D9"),
)


def style_table(ws, header_row: int, widths: list[int], badge_cols: tuple[int, ...] = ()):
    for col_idx, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = w
        cell = ws.cell(row=header_row, column=col_idx)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[header_row].height = 26

    max_row = ws.max_row
    max_col = len(widths)
    for r in range(header_row + 1, max_row + 1):
        for c in range(1, max_col + 1):
            cell = ws.cell(row=r, column=c)
            cell.font = BODY_FONT
            cell.border = THIN_BORDER
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            if c in badge_cols and str(cell.value) in BADGE_STYLES:
                fill, fnt = BADGE_STYLES[str(cell.value)]
                cell.fill = fill
                cell.font = fnt
                cell.alignment = Alignment(horizontal="center", vertical="top", wrap_text=True)

    if max_row >= header_row:
        ws.auto_filter.ref = f"A{header_row}:{get_column_letter(max_col)}{max_row}"
    ws.freeze_panes = f"A{header_row + 1}"


def build_excel(xlsx_path: Path, meta: dict, bulletin: list, chart_rows: list, text_rows: list, total_pdf_pages: int):
    wb = Workbook()

    # --- ONGLET 1 : VUE D'ENSEMBLE ---
    ws1 = wb.active
    ws1.title = "1_Vue_Ensemble"
    ws1.views.sheetView[0].showGridLines = True

    ws1["A1"] = xls_safe(f"SYNTHÈSE AMENDEMENT AIRAC {meta['full_cycle']} — AIP FRANCE (SIA)")
    ws1["A1"].font = Font(name="Calibri", size=14, bold=True, color="1F4E78")

    nb_imp_charts = sum(1 for r in chart_rows if r["importance"] == "Important")
    nb_imp_text = sum(1 for r in text_rows if r["importance"] == "Important")
    nb_pagin = sum(1 for r in text_rows if r["importance"] == "Pagination")

    kpis = [
        ("Cycle AIRAC", meta["full_cycle"]),
        ("Date d'entrée en vigueur", meta["eff_date"] or "Voir p.1"),
        ("Pages totales du PDF", f"{total_pdf_pages} pages (Bulletin : p. 1 à {meta['bulletin_end_page']})"),
        ("Cartes AD 2 touchées", f"{len(chart_rows)} entrée(s) dont {nb_imp_charts} importante(s)"),
        ("Changements GEN / ENR / AD Texte", f"{len(text_rows) - nb_pagin} bloc(s) modifié(s) dont {nb_imp_text} important(s)"),
        ("Pages rééditées sans marqueur", f"{nb_pagin} page(s) (décalage de pagination probable)"),
    ]
    for idx, (k, v) in enumerate(kpis, start=3):
        ws1.cell(row=idx, column=1, value=xls_safe(k)).font = BOLD_FONT
        ws1.cell(row=idx, column=2, value=xls_safe(v)).font = BODY_FONT

    row_cursor = 11
    ws1.cell(row=row_cursor, column=1, value="FOCUS AÉRODROMES (AD 2)").font = SUB_FONT
    ws1.cell(row=row_cursor, column=1).fill = SUB_FILL
    row_cursor += 1

    ad_headers = ["OACI", "Nom Aérodrome", "Cartes créées", "Cartes modifiées", "Cartes supprimées", "Blocs texte AD 2", "Diagnostic rapide"]
    for c, h in enumerate(ad_headers, start=1):
        cell = ws1.cell(row=row_cursor, column=c, value=h)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
    row_cursor += 1

    ad_stats = defaultdict(lambda: {"new": 0, "mod": 0, "del": 0, "txt": 0})
    for r in chart_rows:
        if r["oaci"]:
            if r["action"] == "Nouvelle":
                ad_stats[r["oaci"]]["new"] += 1
            elif r["action"] == "Supprimée (NIL)":
                ad_stats[r["oaci"]]["del"] += 1
            else:
                ad_stats[r["oaci"]]["mod"] += 1
    for r in text_rows:
        if r["oaci"] and r["importance"] != "Pagination":
            ad_stats[r["oaci"]]["txt"] += 1

    for oaci in sorted(ad_stats):
        st = ad_stats[oaci]
        if st["new"] > 0 and st["del"] > 0:
            diag = "Refonte de procédures (créations + suppressions)"
        elif st["del"] > 0:
            diag = "Suppression(s) de carte(s)"
        elif st["new"] > 0:
            diag = "Nouvelle(s) carte(s)"
        elif st["mod"] > 0:
            diag = "Mise à jour de cartes"
        else:
            diag = "Texte AD 2 uniquement"

        vals = [oaci, meta["oaci_names"].get(oaci, ""), st["new"], st["mod"], st["del"], st["txt"], diag]
        for c, v in enumerate(vals, start=1):
            cell = ws1.cell(row=row_cursor, column=c, value=xls_safe(v))
            cell.font = BOLD_FONT if c == 1 else BODY_FONT
            cell.border = THIN_BORDER
        row_cursor += 1

    row_cursor += 2
    ws1.cell(row=row_cursor, column=1, value="RÉPARTITION PAR CHAPITRE AIP (HORS GEN 0.2 / 0.4)").font = SUB_FONT
    ws1.cell(row=row_cursor, column=1).fill = SUB_FILL
    row_cursor += 1

    ch_headers = ["Chapitre", "Pages insérées (Bulletin)", "Pages supprimées (NIL)", "Changements extraits", "Sans marqueur (pagination)"]
    for c, h in enumerate(ch_headers, start=1):
        cell = ws1.cell(row=row_cursor, column=c, value=h)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
    row_cursor += 1

    chap_stats = defaultdict(lambda: {"ins": 0, "del": 0, "chg": 0, "pag": 0})
    for e in bulletin:
        if e["ref"].startswith(("GEN 0.2", "GEN 0.4")):
            continue
        ch = "AD 2 (Cartes & Texte)" if e["ref"].startswith("AD 2") else get_chapter(e["ref"])
        if e["statut"] == "SUPPRESSION_PAGE":
            chap_stats[ch]["del"] += 1
        else:
            chap_stats[ch]["ins"] += 1

    for r in chart_rows:
        chap_stats["AD 2 (Cartes & Texte)"]["chg"] += 1
    for r in text_rows:
        ch = "AD 2 (Cartes & Texte)" if r["ref_aip"].startswith("AD 2") else r["chapitre"]
        if r["importance"] == "Pagination":
            chap_stats[ch]["pag"] += 1
        else:
            chap_stats[ch]["chg"] += 1

    for ch in sorted(chap_stats):
        st = chap_stats[ch]
        for c, v in enumerate([ch, st["ins"], st["del"], st["chg"], st["pag"]], start=1):
            cell = ws1.cell(row=row_cursor, column=c, value=xls_safe(v))
            cell.font = BOLD_FONT if c == 1 else BODY_FONT
            cell.border = THIN_BORDER
        row_cursor += 1

    for col_idx, w in enumerate([26, 30, 18, 18, 20, 18, 42], start=1):
        ws1.column_dimensions[get_column_letter(col_idx)].width = w

    # --- ONGLET 2 : AÉRODROMES & CARTES (AD 2) ---
    ws2 = wb.create_sheet("2_Cartes_AD2")
    headers_2 = [
        "OACI", "Aérodrome", "Page PDF", "Carte / Référence",
        "Action", "Note pied de page (CHG)", "Nature", "Importance", "Statut Aurora",
    ]
    safe_append(ws2, headers_2)
    for r in chart_rows:
        safe_append(ws2, [
            r["oaci"], r["ad_name"], r["page_pdf"], r["carte"],
            r["action"], r["note_chg"], r["nature"], r["importance"], "",
        ])
    style_table(ws2, header_row=1, widths=[9, 24, 13, 34, 16, 48, 28, 15, 18], badge_cols=(5, 8))

    # --- ONGLET 3 : ESPACES, ROUTES & TEXTES (GEN / ENR / AD) ---
    ws3 = wb.create_sheet("3_Textes_GEN_ENR_AD")
    headers_3 = [
        "Chapitre", "Référence AIP", "OACI", "Page PDF", "Action / Marqueur",
        "Nature", "Importance", "Synthèse IA du changement", "Extrait brut du PDF", "Statut Aurora",
    ]
    safe_append(ws3, headers_3)
    for r in text_rows:
        safe_append(ws3, [
            r["chapitre"], r["ref_aip"], r["oaci"], r["page_pdf"], r["action"],
            r["nature"], r["importance"], r["synthese_ia"], r["extrait_brut"], "",
        ])
    style_table(ws3, header_row=1, widths=[15, 18, 9, 13, 20, 26, 15, 52, 60, 18], badge_cols=(7,))

    wb.save(xlsx_path)


# =============================================================================
# 6. TRAITEMENT COMPLET D'UN FICHIER PDF AIRAC
# =============================================================================

def process_pdf(pdf_path: Path):
    doc = pymupdf.open(pdf_path)
    out_dir = pdf_path.parent
    print(f"\nAnalyse de : {pdf_path.name} ({len(doc)} pages)")

    meta, bulletin = parse_bulletin(doc)
    print(f"Cycle : AIRAC {meta['full_cycle']} | Entrée en vigueur : {meta['eff_date']} | Bulletin p.1-{meta['bulletin_end_page']}")

    inserted_text_refs = {}
    bulletin_charts_by_oaci = defaultdict(list)
    chart_rows = []
    text_rows = []

    for e in bulletin:
        if e["ref"].startswith(("GEN 0.2", "GEN 0.4")):
            continue
        if e["statut"] == "SUPPRESSION_PAGE":
            if e["is_chart"]:
                short_name = re.sub(rf"^AD\s+2\s+{e['oaci']}\s*", "", e["ref"])
                nature, imp = classify_chart_change("Supprimée (NIL)", "", short_name)
                chart_rows.append({
                    "oaci": e["oaci"],
                    "ad_name": meta["oaci_names"].get(e["oaci"], ""),
                    "page_pdf": f"Bulletin p.{e['page_bulletin']}",
                    "carte": short_name or e["ref"],
                    "action": "Supprimée (NIL)",
                    "note_chg": "Carte retirée de l'AIP (mention NIL au bulletin)",
                    "nature": nature,
                    "importance": imp,
                    "sort_key": (e["oaci"], 0, e["page_bulletin"]),
                })
            else:
                nature, imp = classify_text_section(e["ref"], has_markers=True, statut="SUPPRESSION_PAGE")
                text_rows.append({
                    "chapitre": get_chapter(e["ref"]),
                    "ref_aip": e["ref"],
                    "oaci": e["oaci"],
                    "page_pdf": f"Bulletin p.{e['page_bulletin']}",
                    "action": "Supprimée (NIL)",
                    "nature": nature,
                    "importance": "Important" if imp != "Routine" else "Routine",
                    "synthese_ia": f"Suppression définitive de la page {e['ref']} (NIL au bulletin).",
                    "extrait_brut": f"Page {e['ref']} retirée sans remplaçante.",
                    "is_pagination": 0,
                    "pno_sort": e["page_bulletin"],
                })
        else:
            if e["is_chart"]:
                bulletin_charts_by_oaci[e["oaci"]].append({"ref": e["ref"], "statut": e["statut"], "used": False})
            else:
                inserted_text_refs[e["ref"]] = e["statut"]

    if meta["short_cycle"]:
        cy_re = re.escape(meta["short_cycle"])
        chg_re = re.compile(rf"AMDT\s+{cy_re}\s*CHG\s*:\s*([^\n]+)", re.IGNORECASE)
    else:
        chg_re = re.compile(r"AMDT\s+\d+/\d+\s*CHG\s*:\s*([^\n]+)", re.IGNORECASE)

    boxes_by_page = defaultdict(list)

    for pno in range(meta["bulletin_end_page"], len(doc)):
        page = doc[pno]
        aip_ref, chart_hint, oaci, page_tag, full_txt = get_page_info(page)

        if not full_txt.strip() or aip_ref.startswith(("GEN 0.2", "GEN 0.4")):
            continue

        m_chg = chg_re.search(full_txt)
        has_current_tag = bool(meta["amdt_tag"] and page_tag == meta["amdt_tag"])

        # --- CAS 1 : CARTE AD 2 ---
        is_chart_page = bool(oaci and (m_chg or (is_ad2_chart_ref(chart_hint) and has_current_tag)))
        if is_chart_page:
            candidates = [c for c in bulletin_charts_by_oaci.get(oaci, []) if not c["used"]]
            matched_entry = None
            if candidates:
                up_txt = full_txt.upper()
                best_score, best_c = -1, candidates[0]
                for c in candidates:
                    toks = [t for t in c["ref"].split()[3:] if len(t) >= 2]
                    score = sum(1 for t in toks if t in up_txt)
                    if score > best_score:
                        best_score, best_c = score, c
                matched_entry = best_c
                matched_entry["used"] = True

            official_ref = matched_entry["ref"] if matched_entry else (chart_hint or aip_ref or f"CARTE {oaci}")
            short_chart = re.sub(rf"^AD\s+2\s+{oaci}\s*", "", official_ref).strip() or official_ref
            statut_chart = matched_entry["statut"] if matched_entry else "MODIFICATION_PAGE"

            note = clean_chg_note(m_chg.group(0)) if m_chg else "Nouvelle carte (sans note CHG)"
            action = "Nouvelle" if (statut_chart == "NOUVELLE_PAGE" or re.search(r"1[èe]re\s+[ée]dition", note, re.I)) else "Modifiée"
            nature, imp = classify_chart_change(action, note, short_chart)

            chart_rows.append({
                "oaci": oaci,
                "ad_name": meta["oaci_names"].get(oaci, ""),
                "page_pdf": pno + 1,
                "carte": short_chart,
                "action": action,
                "note_chg": note,
                "nature": nature,
                "importance": imp,
                "sort_key": (oaci, 1, pno + 1),
            })
            boxes_by_page[pno + 1].append((
                pymupdf.Rect(20, page.rect.height - 90, page.rect.width - 20, page.rect.height - 10),
                (0.85, 0.0, 0.55),
            ))
            continue

        # --- CAS 2 : CARTE ENR AVEC CHG ---
        if m_chg and not oaci:
            note = clean_chg_note(m_chg.group(0))
            nature, imp = classify_text_section(aip_ref, has_markers=True, statut="MODIFICATION_PAGE")
            text_rows.append({
                "chapitre": get_chapter(aip_ref),
                "ref_aip": aip_ref or "CARTE ENR",
                "oaci": "",
                "page_pdf": pno + 1,
                "action": "Carte (CHG)",
                "nature": nature,
                "importance": imp,
                "synthese_ia": f"Note CHG de la carte : {note}",
                "extrait_brut": m_chg.group(0).strip(),
                "is_pagination": 0,
                "pno_sort": pno + 1,
            })
            boxes_by_page[pno + 1].append((
                pymupdf.Rect(20, page.rect.height - 90, page.rect.width - 20, page.rect.height - 10),
                (0.85, 0.0, 0.55),
            ))
            continue

        in_bulletin = aip_ref in inserted_text_refs
        if not in_bulletin and not has_current_tag:
            continue

        statut_page = inserted_text_refs.get(aip_ref, "MODIFICATION_PAGE")
        markers = detect_markers(page)

        # --- CAS 3 : PAGE TEXTE / TABLEAU AVEC MARQUEURS ---
        if markers:
            h_rules, v_rules = get_table_grid(page)
            blocks = extract_table_blocks(page, markers, h_rules, v_rules) if len(h_rules) >= 2 else extract_prose_blocks(page, markers)
            nature, imp = classify_text_section(aip_ref, has_markers=True, statut=statut_page)

            for b in blocks:
                text_rows.append({
                    "chapitre": get_chapter(aip_ref),
                    "ref_aip": aip_ref,
                    "oaci": oaci if aip_ref.startswith("AD 2") else "",
                    "page_pdf": pno + 1,
                    "action": f"Modifié ({b['motif']})",
                    "nature": nature,
                    "importance": imp,
                    "synthese_ia": "[En attente synthèse IA]",
                    "extrait_brut": b["texte"],
                    "is_pagination": 0,
                    "pno_sort": pno + 1,
                })
                boxes_by_page[pno + 1].append((b["bbox"], (0.85, 0.0, 0.55)))
        else:
            # --- CAS 4 : PAGE AU BULLETIN MAIS SANS MARQUEUR ---
            extrait = " ".join(
                ln.strip() for ln in full_txt.splitlines()
                if ln.strip() and "~~~eaip" not in ln and "AIP FRANCE" not in ln
            )[:500]
            nature, imp = classify_text_section(aip_ref, has_markers=False, statut=statut_page)
            if statut_page == "NOUVELLE_PAGE":
                synthese = "[En attente synthèse IA — Nouvelle page]"
                is_pag = 0
                boxes_by_page[pno + 1].append((pymupdf.Rect(25, 45, page.rect.width - 25, page.rect.height - 35), (0.0, 0.45, 0.85)))
            else:
                synthese = "Aucun marqueur détecté (réédition probable pour décalage de pagination)."
                is_pag = 1

            text_rows.append({
                "chapitre": get_chapter(aip_ref),
                "ref_aip": aip_ref,
                "oaci": oaci if aip_ref.startswith("AD 2") else "",
                "page_pdf": pno + 1,
                "action": "Nouvelle page" if statut_page == "NOUVELLE_PAGE" else "Sans marqueur",
                "nature": nature,
                "importance": imp,
                "synthese_ia": synthese,
                "extrait_brut": extrait,
                "is_pagination": is_pag,
                "pno_sort": pno + 1,
            })

    chart_rows.sort(key=lambda r: r["sort_key"])
    text_rows.sort(key=lambda r: (r["is_pagination"], r["pno_sort"]))

    # --- SYNTHÈSE IA GEMINI SUR L'ONGLET 3 ---
    enrich_text_rows_with_ai(text_rows, Path(__file__).parent)

    cy_slug = f"{meta['cycle_num']:02d}_{meta['cycle_year']}" if meta["cycle_num"] else pdf_path.stem
    xlsx_path = out_dir / f"Synthese_AIRAC_{cy_slug}.xlsx"
    ctrl_pdf = out_dir / f"Controle_Visuel_AIRAC_{cy_slug}.pdf"

    build_excel(xlsx_path, meta, bulletin, chart_rows, text_rows, len(doc))

    out_doc = pymupdf.open()
    for pno in sorted(boxes_by_page):
        out_doc.insert_pdf(doc, from_page=pno - 1, to_page=pno - 1)
        pg = out_doc[-1]
        for box, col in boxes_by_page[pno]:
            pg.draw_rect(box, color=col, width=1.4)
    if len(out_doc) > 0:
        out_doc.save(ctrl_pdf)

    print("=" * 65)
    print(f"TERMINÉ pour AIRAC {meta['full_cycle']} :")
    print(f"  1. {xlsx_path.name}")
    print(f"  2. {ctrl_pdf.name} ({len(boxes_by_page)} pages encadrées)")
    print("=" * 65)


def main():
    for pdf_file in select_pdfs():
        process_pdf(pdf_file)


if __name__ == "__main__":
    main()