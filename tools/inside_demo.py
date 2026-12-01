# Translate one ingredient list with DeepL, without and with a five-entry glossary.
import json, os, urllib.request

KEY = open(os.environ["DEEPL_KEY_FILE"], encoding="utf-8-sig").read().strip()
BASE = "https://api-free.deepl.com" if KEY.endswith(":fx") else "https://api.deepl.com"
TEXT = "Ingredients: wheat flour, drinking water, baker's yeast, corn starch, cane sugar, salt."
ENTRIES = {"water": "Wasser", "yeast": "Hefe", "starch": "Stärke", "sugar": "Zucker", "salt": "Salz"}

def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Authorization", "DeepL-Auth-Key " + KEY)
    if data:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req) as r:
        raw = r.read().decode()
        return json.loads(raw) if raw else None

def translate(glossary_id=None):
    body = {"text": [TEXT], "source_lang": "EN", "target_lang": "DE"}
    if glossary_id:
        body["glossary_id"] = glossary_id
    return call("POST", "/v2/translate", body)["translations"][0]["text"]

tsv = "\n".join(f"{a}\t{b}" for a, b in ENTRIES.items())
gid = call("POST", "/v3/glossaries", {"name": "inside-demo", "dictionaries": [
    {"source_lang": "en", "target_lang": "de", "entries": tsv, "entries_format": "tsv"}]})["glossary_id"]
try:
    print("source:")
    print("  " + TEXT)
    print("without glossary:")
    print("  " + translate())
    print("with glossary (" + ", ".join(ENTRIES) + "):")
    print("  " + translate(gid))
finally:
    call("DELETE", "/v3/glossaries/" + gid)
