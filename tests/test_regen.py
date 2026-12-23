"""Tests unitaires de regenerate_item_summary avec Gemini simulé."""
import sys, json
from pathlib import Path as _Path
ROOT = str(_Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)
import airac_engine as ae

item = {
    "ref_aip": "AD 2-LF-123", "oaci": "LFRS", "category": "Texte",
    "action": "Modifié (barre)", "extrait_brut": "Nouvelle fréquence 118.500",
    "summary": "Fréquence modifiée.", "nature": "Données aérodrome",
    "importance": "Important",
}

class FakeModels:
    def __init__(self, script): self.script = script
    def list(self):
        class M:
            name = "fake-model"
        return [M(), M()]  # 2 modèles pour tester la bascule
    def generate_content(self, model, contents, config):
        outcome = self.script.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        class R: text = json.dumps(outcome)
        return R()

class FakeClient:
    def __init__(self, script): self.models = FakeModels(script)

def run(script):
    ae.read_gemini_api_key = lambda d: "fake-key"
    ae.genai.Client = lambda api_key=None: FakeClient(script)
    return ae.regenerate_item_summary(item, project_dir=None)

# 1. Succès direct
out = run([[{"id": 1, "synthese": "Nouvelle fréquence 118.5000 assignée à LFRS.", "nature": "x", "importance": "x"}]])
assert out == "Nouvelle fréquence 118.5000 assignée à LFRS.", out
print("1. succès direct OK :", out)

# 2. Bascule de modèle (429 sur le 1er, succès sur le 2e)
out = run([RuntimeError("429 quota exceeded"), [{"id": 1, "synthese": "Version 2 précise.", "nature": "x", "importance": "x"}]])
assert out == "Version 2 précise.", out
print("2. bascule de modèle OK :", out)

# 3. Erreur non transitoire → arrêt immédiat, RuntimeError clair
try:
    run([RuntimeError("connection refused")])
    raise SystemExit("3. échoué : aurait dû lever")
except RuntimeError as e:
    assert "connection refused" in str(e)
    print("3. erreur non transitoire OK :", e)

# 4. Tous les modèles en échec → RuntimeError
try:
    run([RuntimeError("429 x"), RuntimeError("503 y")])
    raise SystemExit("4. échoué : aurait dû lever")
except RuntimeError as e:
    print("4. échec total OK :", e)

# 5. Réponse vide → RuntimeError
try:
    run([[], []])
    raise SystemExit("5. échoué : aurait dû lever")
except RuntimeError as e:
    print("5. réponse vide OK :", e)

# 6. Clé absente → RuntimeError sans appel réseau
ae.read_gemini_api_key = lambda d: None
try:
    ae.regenerate_item_summary(item, project_dir=None)
    raise SystemExit("6. échoué")
except RuntimeError as e:
    print("6. clé absente OK :", e)

# 7. L'item d'entrée n'est PAS modifié (nature/importance/summary intacts)
assert item["summary"] == "Fréquence modifiée." and item["nature"] == "Données aérodrome" and item["importance"] == "Important"
print("7. item non modifié par la fonction OK")

# 8. Le cache IA n'est jamais ouvert/écrit par la fonction
import pathlib
orig = pathlib.Path.write_text
pathlib.Path.write_text = lambda *a, **k: (_ for _ in ()).throw(AssertionError("écriture cache !"))
ae.read_gemini_api_key = lambda d: "fake-key"
try:
    run([[{"id": 1, "synthese": "ok", "nature": "x", "importance": "x"}]])
finally:
    pathlib.Path.write_text = orig
print("8. aucun accès en écriture disque OK")

print("\nTOUS LES TESTS UNITAIRES SONT VERTS")
