"""Tests — base de référence : extraction, magasin, transfert, comparaison."""

import json
import re
import shutil
import sys
import types as pytypes
from pathlib import Path

import pymupdf

from pathlib import Path as _Path
ROOT = str(_Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)

import airac_engine as eng
from airac_engine import (
    base_category,
    base_ref_key,
    build_base_store,
    compare_item_to_base,
    extract_page_reference,
    find_base_page,
    load_base_index,
    load_base_meta,
    normalize_cycle,
    transfer_pages_to_base,
)

PASS = 0
FAIL = 0


def check(label, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ok  {label}")
    else:
        FAIL += 1
        print(f"FAIL  {label} {detail}")


print("== normalize_cycle ==")
check("12 -> ('12/2026', 12) avec année par défaut", normalize_cycle("12", default_year=2026) == ("12/2026", 12))
check("8 -> ('08/2027', 8) avec année par défaut", normalize_cycle("8", default_year=2027) == ("08/2027", 8))
check("sans année -> N/AAAA (année courante)", re.fullmatch(r"12/\d{4}", normalize_cycle("12")[0]) is not None, normalize_cycle("12")[0])
check("12/2026 -> ('12/2026', 12)", normalize_cycle("12/2026") == ("12/2026", 12))
check("A-2026-12 -> ('12/2026', 12)", normalize_cycle("A-2026-12") == ("12/2026", 12))
check("abc -> num 0", normalize_cycle("abc")[1] == 0)
check("0 -> num 0", normalize_cycle("0")[1] == 0)
check("'99' -> num 0", normalize_cycle("99")[1] == 0)

print("== base_ref_key ==")
check(
    "AD-2.LFRG-3 == AD 2 LFRG .3",
    base_ref_key("AD-2.LFRG-3") == base_ref_key("AD 2 LFRG .3"),
)
check(
    "AD 2 LFDH.11 == AD 2 LFDH .11",
    base_ref_key("AD 2 LFDH.11") == base_ref_key("AD 2 LFDH .11"),
)
check(
    "ENR 2.1 -59 == ENR 2.1-59",
    base_ref_key("ENR 2.1 -59") == base_ref_key("ENR 2.1-59"),
)
check(
    "carte casse/espaces",
    base_ref_key("AD 2 LFEC IAC RWY23 RNP")
    == base_ref_key("ad-2  lfec iac rwy23 rnp"),
)
check(
    "GEN 0.4 7 != GEN 0.4 17",
    base_ref_key("GEN 0.4 7") != base_ref_key("GEN 0.4 17"),
)

print("== base_category ==")
check("AD-2.LFDH-3 -> AD", base_category("AD-2.LFDH-3") == "AD")
check("GEN 0.4 7 -> GEN", base_category("GEN 0.4 7") == "GEN")
check("ENR 2.1-59 -> ENR", base_category("ENR 2.1-59") == "ENR")
check("XX 3 -> AUTRES", base_category("XX 3") == "AUTRES")

print("== extract_page_reference (pages réelles) ==")
doc = pymupdf.open(ROOT + "/airac2.pdf")

info = extract_page_reference(doc[432])  # carte LFTZ
check("carte p433 extraite", info["ok"] and info["kind"] == "chart", str(info))
check("carte p433 ref", info["ref"] == "AD 2 LFTZ DATA SID RWY06 RNAV CODE 01", str(info))
check("carte p433 date", info["date_iso"] == "2026-11-26", str(info))

info = extract_page_reference(doc[384])  # carte IAC MT p385 (polices MT)
check("carte MT p385 extraite", info["ok"] and info["kind"] == "chart", str(info))
check("carte MT p385 ref", info["ref"] == "AD 2 LFKJ IAC RWY02 FNA RNP Y", str(info))
check("carte MT p385 date", info["date_iso"] == "2026-11-26", str(info))

info = extract_page_reference(doc[370])  # carte SID MT p371 (polices MT)
check("carte MT SID p371 extraite", info["ok"] and info["kind"] == "chart", str(info))
check("carte MT SID p371 ref", info["ref"] == "AD 2 LFKJ SID RWY20 CONV HORRO", str(info))

info = extract_page_reference(doc[400])  # AD-2.LFDH-3
check("texte p401 extraite", info["ok"] and info["ref"] == "AD-2.LFDH-3", str(info))
check("texte p401 date", info["date_iso"] == "2026-11-06", str(info))
check("texte p401 kind", info["kind"] == "text", str(info))

info = extract_page_reference(doc[20])  # GEN 0.4 7
check("GEN p21 recomposée", info["ok"] and info["ref"] == "GEN 0.4 7", str(info))

info = extract_page_reference(doc[11])  # page blanche
check("page blanche -> ok=False", not info["ok"], str(info))
check("page blanche -> motif", "introuvable" in info["reason"] or "illisible" in info["reason"])

print("== extraction MT paresseuse (porte Gen_) ==")
# Page texte lue en clair : aucun parsing MT (cache reste vide).
cache_t = {}
info = extract_page_reference(doc[400], cache_t)
check("texte clair: ref lue", info["ok"], str(info))
check("texte clair: aucun parsing MT", cache_t == {}, str(cache_t))

# Page sans reference (ni clair ni MT), sans signature Gen_ en en-tete :
# la porte bloque le second passage — aucun parsing non plus.
target = None
for pg in doc:
    res_h, fonts_h = eng._scan_page_header(pg, pg.rect, [])
    if not res_h["ok"] and not any(n.startswith("Gen_") for n in fonts_h):
        target = pg
        break
check("page sans reference trouvee (fixture)", target is not None)
if target is not None:
    cache_t = {}
    info = extract_page_reference(target, cache_t)
    check("sans reference: toujours ok=False", not info["ok"], str(info))
    check("sans reference: porte Gen_ (aucun parsing)", cache_t == {}, str(cache_t))

# Carte MT : le second passage decode toujours, parsing limite aux
# polices d'en-tete.
cache_t = {}
info = extract_page_reference(doc[384], cache_t)
check("carte MT (passe 2): ref decodee", info["ref"] == "AD 2 LFKJ IAC RWY02 FNA RNP Y", str(info))
check("carte MT (passe 2): parsing limite", 0 < len(cache_t) <= 4, str(len(cache_t)))

# Balayage complet du corpus : parses MT bornes, comptages inchanges.
orig_parse = eng.parse_mt_encoding
parse_calls = [0]


def counting_parse(doc_, xref_):
    parse_calls[0] += 1
    return orig_parse(doc_, xref_)


eng.parse_mt_encoding = counting_parse
try:
    cache_t = {}
    kinds_t = {}
    for pg in doc:
        r = extract_page_reference(pg, cache_t)
        kinds_t[r["kind"]] = kinds_t.get(r["kind"], 0) + 1
finally:
    eng.parse_mt_encoding = orig_parse
check("balayage: kinds inchanges", kinds_t == {"": 189, "text": 437, "chart": 150}, str(kinds_t))
check("balayage: parses MT bornes (<=100)", parse_calls[0] <= 100, str(parse_calls[0]))

doc.close()

# page synthétique illisible : jamais de crash
fake_doc = pymupdf.open()
fake_page = fake_doc.new_page(width=595, height=842)
fake_page.insert_text((300, 400), "RIEN D'EXPLOITABLE")
info = extract_page_reference(fake_page)
check("page muette -> ok=False sans crash", not info["ok"], str(info))
fake_doc.close()

print("== build_base_store / transfer / find ==")
tmp = Path("/tmp/basetest2")
if tmp.exists():
    shutil.rmtree(tmp)
tmp.mkdir()

src = pymupdf.open(ROOT + "/airac2.pdf")
sub1 = pymupdf.open()
sub1.insert_pdf(src, from_page=12, to_page=20)   # GEN 0.2-1 + GEN 0.4 1..7
sub1.insert_pdf(src, from_page=400, to_page=400)  # AD-2.LFDH-3
sub1.insert_pdf(src, from_page=432, to_page=432)  # carte LFTZ DATA SID
sub1.save(tmp / "sub1.pdf")
sub2 = pymupdf.open()
sub2.insert_pdf(src, from_page=400, to_page=400)  # remplacement AD-2.LFDH-3
sub2.insert_pdf(src, from_page=600, to_page=600)  # ajout AD-2.LFBC-3
sub2.save(tmp / "sub2.pdf")
src.close()

res = build_base_store(tmp / "sub1.pdf", tmp / "base", "11/2026", source_name="sub1.pdf")
check("import stored=10", res["stored"] == 10, str(res))
check("import skipped=1 (page blanche)", res["skipped"] == 1, str(res))
check("import cycle normalisé", res["cycle"] == ("11/2026"))

meta = load_base_meta(tmp / "base")
check("meta cycle_num=11", meta["cycle_num"] == 11)
check("meta page_count=10", meta["page_count"] == 10)
check("meta ops import", meta["ops"][0]["type"] == "import")

idx = load_base_index(tmp / "base")
check("index 10 entrées", len(idx) == 10)
check("clé carte présente", base_ref_key("AD 2 LFTZ DATA SID RWY06 RNAV CODE 01") in idx)

entry = find_base_page(tmp / "base", "AD 2 LFDH .3")  # variante
check("find via variante", (entry or {}).get("ref") == "AD-2.LFDH-3", str(entry))
entry = find_base_page(tmp / "base", "GEN 0.4 7")
check("find GEN 0.4 7", bool(entry))
check("find absente -> None", find_base_page(tmp / "base", "ZZ 9-9") is None)

entry = find_base_page(tmp / "base", "AD 2 LFTZ DATA SID RWY06 RNAV CODE 01")
check("carte stockée kind=chart", (entry or {}).get("kind") == "chart", str(entry))
img = tmp / "base" / entry["image"]
txt = tmp / "base" / entry["text"]
check("jpg carte existe", img.exists() and img.suffix == ".jpg")
check("txt carte existe", txt.exists() and "LFTZ" in txt.read_text(encoding="utf-8")[:2000])

print("== build_base_store : progression décimale + ETA, permutation durcie ==")
check("eta 0 s", eng._format_eta(0) == "~0 s", eng._format_eta(0))
check("eta 45 s", eng._format_eta(45) == "~45 s", eng._format_eta(45))
check("eta 89 s", eng._format_eta(89) == "~89 s", eng._format_eta(89))
check("eta 120 s", eng._format_eta(120) == "~2 min", eng._format_eta(120))
check("eta 600 s", eng._format_eta(600) == "~10 min", eng._format_eta(600))
check("eta 3660 s", eng._format_eta(3660) == "~1 h 01 min", eng._format_eta(3660))

src_eta = pymupdf.open(ROOT + "/airac2.pdf")
sub3 = pymupdf.open()
sub3.insert_pdf(src_eta, from_page=0, to_page=119)  # 120 pages
sub3.save(tmp / "sub3.pdf")
src_eta.close()

progress_calls = []
build_base_store(
    tmp / "sub3.pdf",
    tmp / "base_eta",
    "12/2026",
    on_progress=lambda pct, msg: progress_calls.append((pct, msg)),
)
pcts = [c[0] for c in progress_calls]
check("progression: appels reçus", len(pcts) >= 3, str(pcts))
check(
    "progression: monotone croissante",
    all(b >= a for a, b in zip(pcts, pcts[1:])),
    str(pcts),
)
check(
    "progression: décimale présente",
    any(abs(p - round(p)) > 1e-9 for p in pcts),
    str(pcts),
)
check("progression: termine à 100", pcts[-1] == 100.0, str(pcts))
check(
    "ETA : absente au démarrage",
    bool(progress_calls) and "reste ~" not in progress_calls[0][1],
    progress_calls[0][1] if progress_calls else "",
)
check(
    "ETA présente après 100 pages",
    any("reste ~" in m for _, m in progress_calls),
    str(progress_calls[-3:]),
)

# Permutation durcie : un aside résiduel est purgé au build suivant.
aside = tmp / ".base_eta.old"
aside.mkdir(exist_ok=True)
(aside / "junk.txt").write_text("x", encoding="utf-8")
build_base_store(tmp / "sub1.pdf", tmp / "base_eta", "11/2026", source_name="sub1.pdf")
check("aside purgé après build", not aside.exists())
check(
    "base remplacée après build",
    load_base_meta(tmp / "base_eta")["page_count"] == 10,
)

# Reprise : magasin absent + aside présent (crash entre renommages).
store_eta = tmp / "base_eta"
store_eta.rename(aside)
check("store absent avant reprise", not store_eta.exists())
build_base_store(tmp / "sub1.pdf", store_eta, "11/2026", source_name="sub1.pdf")
check(
    "reprise aside: base reconstruite",
    find_base_page(store_eta, "AD-2.LFDH-3") is not None,
)
check("reprise aside: aucun reste", not aside.exists())

# Rendu différencié : cartes 155 dpi, pages texte 110 dpi (base_eta = sub1).
idx_eta = load_base_index(tmp / "base_eta")
chart_entry = next(e for e in idx_eta.values() if e.get("kind") == "chart")
text_entry = next(e for e in idx_eta.values() if e.get("kind") == "text")


def _jpg_width(entry):
    return pymupdf.Pixmap(str(tmp / "base_eta" / entry["image"])).width


check(
    "dpi cartes = 155 (image ~1280px)",
    _jpg_width(chart_entry) > 1200,
    str(_jpg_width(chart_entry)),
)
check(
    "dpi texte = 110 (image ~910px)",
    850 < _jpg_width(text_entry) < 1000,
    str(_jpg_width(text_entry)),
)
check(
    "catégorie AD",
    entry["image"].startswith("pages/AD/"),
    entry["image"],
)

entry_before = find_base_page(tmp / "base", "AD-2.LFDH-3")
num_before = entry_before["page_num"]
res2 = transfer_pages_to_base(tmp / "sub2.pdf", tmp / "base", "12", source_name="sub2.pdf")
check("transfert ajout=1", res2["added"] == 1, str(res2))
check("transfert remplacé=1", res2["updated"] == 1, str(res2))
check("transfert cycle=12/AAAA", res2["cycle"].startswith("12/") and res2["cycle_num"] == 12, str(res2))

entry_after = find_base_page(tmp / "base", "AD-2.LFDH-3")
check("remplacement conserve page_num", entry_after["page_num"] == num_before)
check("remplacement change source", entry_after["source"] == "sub2.pdf")

meta = load_base_meta(tmp / "base")
check("meta ops transfer", meta["ops"][-1]["type"] == "transfer")
check("meta cycle avancé", meta["cycle"].startswith("12/") and meta["cycle_num"] == 12)
check("meta page_count=11", meta["page_count"] == 11, str(meta["page_count"]))
check("nouvelle page numérotée après", find_base_page(tmp / "base", "AD-2.LFBC-3")["page_num"] == 12)


print("== régression : chapitres AD 1.x + dates collées ==")
doc2 = pymupdf.open(ROOT + "/airac.pdf")
expect = {171: "AD 1.6-3", 175: "AD 1.6-7", 179: "AD 1.7-1", 119: "AD 1.1-5", 121: "AD 1.1-7"}
for pno, ref in expect.items():
    info = extract_page_reference(doc2[pno - 1])
    check(f"p{pno} -> {ref}", info["ok"] and info["ref"] == ref, str(info))
info = extract_page_reference(doc2[174])
check("p175 date 24 DEC 2026", info["date_iso"] == "2026-12-24", str(info))
info = extract_page_reference(doc2[120])
check("p121 date collée au marqueur", info["date_iso"] == "2026-12-24", str(info))
doc2.close()

print("== compare_item_to_base (IA factice) ==")

captured = {"calls": []}


class FakeTypes:
    class GenerateContentConfig:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    class Part:
        @staticmethod
        def from_bytes(data=None, mime_type=None):
            part = pytypes.SimpleNamespace()
            part.kind = "bytes"
            part.data = data
            part.mime_type = mime_type
            return part


class FakeResponse:
    def __init__(self, text):
        self.text = text


class FakeModels:
    def __init__(self, script):
        self.script = list(script)

    def generate_content(self, model=None, contents=None, config=None):
        captured["calls"].append({"model": model, "contents": contents, "config": config})
        action = self.script.pop(0)
        if isinstance(action, Exception):
            raise action
        return FakeResponse(action)


def fake_client_factory(models):
    def factory(api_key=None):
        return pytypes.SimpleNamespace(models=models)

    return factory


saved = (
    eng.genai,
    eng.types,
    eng.list_candidate_models,
    eng.read_gemini_api_key,
)
eng.types = FakeTypes
eng.list_candidate_models = lambda client: ["m1", "m2"]
eng.read_gemini_api_key = lambda project_dir: "fake-key"

item = {
    "ref_aip": "AD 2 LFDH.11",
    "oaci": "LFDH",
    "category": "T",
    "action": "Modifié (barre)",
    "bbox": [10.0, 20.0, 30.0, 40.0],
    "extrait_brut": "TAF 180/05 → TAF 210/08",
}

# 1) voie texte
models = FakeModels(['[{"id":1,"synthese":"ancien → nouveau","nature":"n","importance":"i"}]'])
eng.genai = pytypes.SimpleNamespace(Client=fake_client_factory(models))
out = compare_item_to_base(
    item,
    project_dir=Path("."),
    base_text="TAF 180/05 zone MET LFDH",
    base_date="16 APR 2026",
    new_date="26 NOV 2026",
)
check("texte : synthèse renvoyée", out == "ancien → nouveau", out)
call = captured["calls"][-1]
check("texte : un seul contenu texte", len(call["contents"]) == 1 and isinstance(call["contents"][0], str))
check("texte : base incluse", "TAF 180/05 zone MET LFDH" in call["contents"][0])
check("texte : extrait inclus", "TAF 180/05 → TAF 210/08" in call["contents"][0])
check("texte : consigne ancien→nouveau", "ancien" in call["contents"][0] and "→" in call["contents"][0])
check("texte : mention modification", "Modifi" in call["contents"][0])
check("config : schéma BlockAISummary", call["config"].response_schema == list[eng.BlockAISummary])
check("config : system_instruction", bool(call["config"].system_instruction))

# 2) voie carte (images)
models = FakeModels(['[{"id":1,"synthese":"avant X -> apres Y","nature":"n","importance":"i"}]'])
eng.genai = pytypes.SimpleNamespace(Client=fake_client_factory(models))
out = compare_item_to_base(
    dict(item, category="Carte"),
    project_dir=Path("."),
    base_text="",
    base_image=b"JPEGDATA",
    new_image=b"PNGDATA",
    base_date="19 MAR 2026",
    new_date="26 NOV 2026",
)
check("carte : synthèse renvoyée", out == "avant X -> apres Y", out)
call = captured["calls"][-1]
contents = call["contents"]
check("carte : 3 contenus (texte + 2 images)", len(contents) == 3)
check("carte : image base jpeg", contents[1].mime_type == "image/jpeg" and contents[1].data == b"JPEGDATA")
check("carte : image nouvelle png", contents[2].mime_type == "image/png" and contents[2].data == b"PNGDATA")
check("carte : mention Image 1/2", "Image 1" in contents[0] and "Image 2" in contents[0])

# 3) réponse vide -> erreur
models = FakeModels(["[]", "[]"])
eng.genai = pytypes.SimpleNamespace(Client=fake_client_factory(models))
try:
    compare_item_to_base(item, project_dir=Path("."), base_text="t")
    check("réponse vide -> RuntimeError", False)
except RuntimeError as err:
    check("réponse vide -> RuntimeError", "Échec" in str(err))

# 4) bascule de modèles (404 puis succès)
models = FakeModels(
    [
        Exception("404 model not found"),
        '[{"id":1,"synthese":"ok après bascule","nature":"n","importance":"i"}]',
    ]
)
eng.genai = pytypes.SimpleNamespace(Client=fake_client_factory(models))
out = compare_item_to_base(item, project_dir=Path("."), base_text="t")
check("bascule modèle -> succès", out == "ok après bascule", out)
check("bascule : 2 appels", len(captured["calls"]) >= 2)

# 5) erreur non basculable -> arrêt
models = FakeModels([Exception("unauthenticated 401"), "unused"])
eng.genai = pytypes.SimpleNamespace(Client=fake_client_factory(models))
try:
    compare_item_to_base(item, project_dir=Path("."), base_text="t")
    check("401 -> RuntimeError", False)
except RuntimeError:
    check("401 -> RuntimeError (pas de bascule inutile)", models.script == ["unused"])

eng.genai, eng.types, eng.list_candidate_models, eng.read_gemini_api_key = saved

print("== preview_base_merge / merge_pages_to_base / reprise ==")
mrg = Path("/tmp/basetest_merge")
if mrg.exists():
    shutil.rmtree(mrg)
mrg.mkdir()

src = pymupdf.open(ROOT + "/airac2.pdf")
pdf_a = pymupdf.open()
pdf_a.insert_pdf(src, from_page=400, to_page=400)  # AD-2.LFDH-3
pdf_a.insert_pdf(src, from_page=432, to_page=432)  # carte LFTZ DATA 01
pdf_a.save(mrg / "pdfA.pdf")

pdf_b = pymupdf.open()
pdf_b.insert_pdf(src, from_page=400, to_page=400)  # maj AD-2.LFDH-3
pdf_b.insert_pdf(src, from_page=600, to_page=600)  # ajout AD-2.LFBC-3
pdf_b.insert_pdf(src, from_page=11, to_page=11)    # page muette
pdf_b.save(mrg / "pdfB.pdf")

pdf_c = pymupdf.open()
pdf_c.insert_pdf(src, from_page=400, to_page=400)  # en regard (cycle 11)
pdf_c.insert_pdf(src, from_page=432, to_page=432)  # maj carte (cycle 12)
pdf_c.insert_pdf(src, from_page=600, to_page=600)  # maj LFBC (cycle 12)
for area in pdf_c[0].search_for("~~~eaip-amdt~~~A-2026-12"):
    pdf_c[0].add_redact_annot(area)
pdf_c[0].apply_redactions()
pdf_c[0].insert_text((60, 820), "~~~eaip-amdt~~~A-2026-11")
# la page carte n'a aucun marqueur : majorité explicite au cycle 12
pdf_c[1].insert_text((60, 820), "~~~eaip-amdt~~~A-2026-12")
pdf_c.save(mrg / "pdfC.pdf")
src.close()
pdf_a.close()
pdf_b.close()
pdf_c.close()

res = eng.build_base_store(mrg / "pdfA.pdf", mrg / "base", "11/2026", source_name="pdfA.pdf")
check("merge: base initiale 2 pages", res["stored"] == 2, str(res))

prev = eng.preview_base_merge(mrg / "pdfB.pdf", mrg / "base")
check("preview to_update=1", prev["to_update"] == 1, str(prev))
check("preview to_add=1", prev["to_add"] == 1, str(prev))
check("preview ignored_no_ref=1", prev["ignored_no_ref"] == 1, str(prev))
check("preview ignored_older=0", prev["ignored_older_amdt"] == 0, str(prev))
check("preview total=3", prev["total"] == 3, str(prev))

meta_before = load_base_meta(mrg / "base")
check("preview n'écrit rien", load_base_meta(mrg / "base") == meta_before and not (mrg / "base" / eng.MERGE_STAGE_NAME).exists())

res = eng.merge_pages_to_base(mrg / "pdfB.pdf", mrg / "base", "12/2026", source_name="pdfB.pdf")
check("merge updated=1", res["updated"] == 1, str(res))
check("merge added=1", res["added"] == 1, str(res))
check("merge skipped_no_ref=1", res["skipped_no_ref"] == 1, str(res))
check("merge pages=3", res["pages"] == 3, str(res))
check("merge cycle normalisé", res["cycle"] == "12/2026", str(res))

meta = load_base_meta(mrg / "base")
check("merge meta cycle_num=12", meta["cycle_num"] == 12, str(meta))
check("merge ops type=merge", meta["ops"][-1]["type"] == "merge", str(meta["ops"][-1]))
check("merge ops compteurs", meta["ops"][-1]["pages_added"] == 1 and meta["ops"][-1]["pages_updated"] == 1 and meta["ops"][-1]["pages_skipped_no_ref"] == 1, str(meta["ops"][-1]))
check("merge ops source", meta["ops"][-1]["source"] == "pdfB.pdf", str(meta["ops"][-1]))
check("merge staging nettoyé", not (mrg / "base" / eng.MERGE_STAGE_NAME).exists())

entry = find_base_page(mrg / "base", "AD-2.LFBC-3")
check("merge ajoutée trouvée", bool(entry), str(entry))
entry = find_base_page(mrg / "base", "AD-2.LFDH-3")
check("merge écrasée : source maj", entry["source"] == "pdfB.pdf", str(entry))

try:
    eng.merge_pages_to_base(mrg / "pdfB.pdf", mrg / "base", "abc", source_name="pdfB.pdf")
    check("merge sans cycle -> ValueError", False)
except ValueError:
    check("merge sans cycle -> ValueError", True)

prev = eng.preview_base_merge(mrg / "pdfC.pdf", mrg / "base")
check("preview en regard: older=1", prev["ignored_older_amdt"] == 1, str(prev))
check("preview en regard: to_update=2", prev["to_update"] == 2, str(prev))
check("preview en regard: to_add=0", prev["to_add"] == 0, str(prev))

res = eng.merge_pages_to_base(mrg / "pdfC.pdf", mrg / "base", "13/2026", source_name="pdfC.pdf")
check("merge en regard ignorée", res["skipped_older_amdt"] == 1, str(res))
check("merge en regard : updated=2", res["updated"] == 2, str(res))
check("merge en regard : added=0", res["added"] == 0, str(res))
check("preview == merge (cohérence)", prev["to_update"] == res["updated"] and prev["to_add"] == res["added"] and prev["ignored_no_ref"] == res["skipped_no_ref"] and prev["ignored_older_amdt"] == res["skipped_older_amdt"], f"{prev} {res}")

meta = load_base_meta(mrg / "base")
check("merge cycle 13 enregistré", meta["cycle"] == "13/2026" and meta["cycle_num"] == 13, str(meta))

# transfer = merge avec type « transfer » (compat API existante)
res = eng.transfer_pages_to_base(mrg / "pdfB.pdf", mrg / "base", "13", source_name="pdfB.pdf")
check("transfert = merge (compteurs)", res["updated"] == 2 and res["added"] == 0 and res["skipped_no_ref"] == 1, str(res))
meta = load_base_meta(mrg / "base")
check("transfert ops type=transfer", meta["ops"][-1]["type"] == "transfer", str(meta["ops"][-1]))

# — reprise après interruption —
base_dir = mrg / "base"
index_before = (base_dir / "index.json").read_text(encoding="utf-8")

# 1) staging interrompu : base inchangée, staging jeté
stage = base_dir / eng.MERGE_STAGE_NAME
(stage / "pages").mkdir(parents=True)
(stage / "journal.json").write_text('{"status": "staging"}', encoding="utf-8")
(stage / "pages" / "junk.txt").write_text("brouillon", encoding="utf-8")
msg = eng.recover_pending_merge(base_dir)
check("reprise staging -> annulé", msg is not None and "inchangée" in msg, str(msg))
check("reprise staging : stage jeté", not stage.exists())
check("reprise staging : index intact", (base_dir / "index.json").read_text(encoding="utf-8") == index_before)

# 2) commit interrompu : roll forward (fichiers posés + index permuté)
stage = base_dir / eng.MERGE_STAGE_NAME
(stage / "pages" / "GEN").mkdir(parents=True)
(stage / "pages" / "GEN" / "0099_test.txt").write_text("repris", encoding="utf-8")
(stage / "journal.json").write_text('{"status": "committing"}', encoding="utf-8")
new_index = json.loads(index_before)
new_index["REPRISE99"] = {"page_num": 99, "ref": "REPRISE 99", "image": "pages/GEN/0099_test.txt", "text": "pages/GEN/0099_test.txt"}
(stage / "index.json").write_text(json.dumps(new_index), encoding="utf-8")
(stage / "base.json").write_text(json.dumps({"ops": [], "cycle": "13/2026", "cycle_num": 13}), encoding="utf-8")
msg = eng.recover_pending_merge(base_dir)
check("reprise commit -> terminé", msg is not None and "terminé" in msg, str(msg))
check("reprise commit : fichier posé", (base_dir / "pages" / "GEN" / "0099_test.txt").read_text(encoding="utf-8") == "repris")
check("reprise commit : index permuté", "REPRISE99" in (base_dir / "index.json").read_text(encoding="utf-8"))
check("reprise commit : stage nettoyé", not stage.exists())
check("reprise sans stage -> None", eng.recover_pending_merge(base_dir) is None)

print("== cycles : format canonique + cycle courant + staleness ==")
from datetime import date as _date

check("format legacy sans année", eng.format_cycle_label("12", "2026-12-19T23:30:00") == "12/2026")
check("format déjà complet", eng.format_cycle_label("13/2026", "") == "13/2026")
check("format 7 sans date -> 07/AAAA", re.fullmatch(r"07/\d{4}", eng.format_cycle_label("7", "")) is not None, eng.format_cycle_label("7", ""))
check("format libellé non numérique", eng.format_cycle_label("abc", "") == "abc")

check("cycle courant 20/12/2026 -> 12/2026", eng.current_airac_cycle(_date(2026, 12, 20)) == ("12/2026", 12))
check("cycle courant 24/12/2026 -> 13/2026", eng.current_airac_cycle(_date(2026, 12, 24)) == ("13/2026", 13))
check("cycle courant 22/01/2026 -> 01/2026", eng.current_airac_cycle(_date(2026, 1, 22)) == ("01/2026", 1))
check("cycle courant 21/01/2027 -> 01/2027", eng.current_airac_cycle(_date(2027, 1, 21)) == ("01/2027", 1))
check("cycle courant 25/12/2025 -> 13/2025", eng.current_airac_cycle(_date(2025, 12, 25)) == ("13/2025", 13))

check("stale : base 11/2026 en dec -> oui", eng.is_cycle_stale("11/2026", 11, today=_date(2026, 12, 20)))
check("stale : base 12/2026 en dec -> non", not eng.is_cycle_stale("12/2026", 12, today=_date(2026, 12, 20)))
check("stale : base 13/2026 en dec (avance) -> non", not eng.is_cycle_stale("13/2026", 13, today=_date(2026, 12, 20)))
check("stale : base 13/2026 le 10/01/2027 -> non", not eng.is_cycle_stale("13/2026", 13, today=_date(2027, 1, 10)))
check("stale : base 13/2026 le 25/01/2027 -> oui", eng.is_cycle_stale("13/2026", 13, today=_date(2027, 1, 25)))
check("stale : legacy sans année repliée", not eng.is_cycle_stale("12", 12, today=_date(2026, 12, 20)))
check("stale : sans numéro -> non", not eng.is_cycle_stale("", 0, today=_date(2026, 12, 20)))

shutil.rmtree(tmp, ignore_errors=True)

print(f"\n=== {PASS} ok, {FAIL} échec(s) ===")
sys.exit(1 if FAIL else 0)
