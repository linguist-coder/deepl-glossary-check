"""Decide DeepL glossary entries by measured effect, not by frequency.

Usage:
  python glossary_eval.py prep    <input.jsonl> <workdir>
  python glossary_eval.py terms   <workdir>
  python glossary_eval.py gate    <workdir> [--dev 200]
  python glossary_eval.py test    <workdir> [--test 150] [--start 0] [--repeats 2]
  python glossary_eval.py report  <workdir>

Input is one JSON object per line with: code, brands, en, de.
The DeepL key is read from the DEEPL_KEY_FILE environment variable.
Translations are cached in <workdir>/cache.sqlite, so a repeat run costs nothing.
"""
import argparse
import collections
import hashlib
import json
import os
import random
import re
import sqlite3
import time
import urllib.error
import urllib.request
from pathlib import Path

BUDGET_STOP = 420_000  # stop before the monthly limit of 500,000 characters
MIN_COUNT = 8
STABLE_SHARE = 0.75
GATE_MIN_OCC = 3
GATE_MAX_ADHERENCE = 0.80
FREQ_TOP_N = 40

EN_MARK = re.compile(r"\b(the|and|contains|sugar|water|salt|flour|oil|milk)\b", re.I)
DE_MARK = re.compile(r"\b(und|enthält|zucker|wasser|salz|mehl|öl|milch)\b", re.I)


# ---------- text handling ----------

def split_items(text):
    """Split an ingredient list on commas outside numbers; parentheses become separators."""
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"^\s*(ingredients?|zutaten)\s*:?", "", text, flags=re.I)
    text = re.sub(r"\d+([.,]\d+)?\s*%", " ", text)
    text = re.sub(r"[()\[\]{}]", "\n", text)
    text = re.sub(r"(?<!\d),|,(?!\d)|[;:·•]|\.\s|\.$", "\n", text)
    return [i for i in (norm_item(x) for x in text.split("\n")) if i]


def norm_item(s):
    s = s.casefold()
    s = re.sub(r"\d+([.,]\d+)?\s*%?", " ", s)
    s = re.sub(r"[*_†‡%.+/\"']", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -")
    return s if re.search(r"[^\W\d_]{3}", s) else ""


def fold(s):
    return s.casefold().replace("ß", "ss")


def has_term(term, text):
    """Word-level match with a short German ending, so Zucker does not match Rohrzucker."""
    pat = r"(?<![^\W\d_])" + re.escape(fold(term)) + r"(?:e|en|er|es|n|s)?(?![^\W\d_])"
    return re.search(pat, fold(text)) is not None


# ---------- DeepL ----------

class DeepL:
    def __init__(self, workdir):
        key_file = os.environ["DEEPL_KEY_FILE"]
        self.key = Path(key_file).read_text(encoding="utf-8-sig").strip()
        self.base = "https://api-free.deepl.com" if self.key.endswith(":fx") else "https://api.deepl.com"
        self.db = sqlite3.connect(Path(workdir) / "cache.sqlite")
        self.db.execute("CREATE TABLE IF NOT EXISTS t (k TEXT PRIMARY KEY, v TEXT)")
        self.sent = 0

    def _call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Authorization", "DeepL-Auth-Key " + self.key)
        if data:
            req.add_header("Content-Type", "application/json")
        for attempt in range(5):
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    raw = r.read().decode()
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                if e.code in (429, 503) and attempt < 4:
                    time.sleep(2 ** attempt * 2)
                    continue
                raise RuntimeError(f"DeepL {e.code}: {e.read().decode()[:200]}")

    def usage(self):
        return self._call("GET", "/v2/usage")["character_count"]

    def make_glossary(self, name, entries):
        tsv = "\n".join(f"{a}\t{b}" for a, b in sorted(entries.items()))
        g = self._call("POST", "/v3/glossaries", {"name": name, "dictionaries": [
            {"source_lang": "en", "target_lang": "de", "entries": tsv, "entries_format": "tsv"}]})
        return g["glossary_id"]

    def drop_glossary(self, gid):
        self._call("DELETE", "/v3/glossaries/" + gid)

    def translate(self, texts, tag, glossary_id=None):
        """tag identifies the glossary contents for the cache."""
        out = {}
        todo = []
        for t in texts:
            k = hashlib.sha256((tag + "\0" + t).encode()).hexdigest()
            row = self.db.execute("SELECT v FROM t WHERE k=?", (k,)).fetchone()
            if row:
                out[t] = row[0]
            else:
                todo.append((t, k))
        need = sum(len(t) for t, _ in todo)
        if todo and self.usage() + need > BUDGET_STOP:
            raise SystemExit(f"budget stop: {self.usage()} used + {need} needed > {BUDGET_STOP}")
        for i in range(0, len(todo), 40):
            batch = todo[i:i + 40]
            body = {"text": [t for t, _ in batch], "source_lang": "EN", "target_lang": "DE"}
            if glossary_id:
                body["glossary_id"] = glossary_id
            res = self._call("POST", "/v2/translate", body)
            for (t, k), r in zip(batch, res["translations"]):
                out[t] = r["text"]
                self.db.execute("INSERT OR REPLACE INTO t VALUES (?,?)", (k, r["text"]))
            self.db.commit()
            self.sent += sum(len(t) for t, _ in batch)
        return out


# ---------- steps ----------

def load(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def save(p, obj):
    Path(p).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def cmd_prep(a):
    wd = Path(a.workdir)
    wd.mkdir(parents=True, exist_ok=True)
    stats = collections.Counter()
    seen, rows = set(), []
    for line in Path(a.input).read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        stats["raw"] += 1
        en, de = r["en"].strip(), r["de"].strip()
        if not EN_MARK.search(en) or DE_MARK.search(en) and not EN_MARK.search(en):
            stats["en_not_english"] += 1
            continue
        if not DE_MARK.search(de):
            stats["de_not_german"] += 1
            continue
        key = fold(en)
        if key in seen:
            stats["duplicate"] += 1
            continue
        seen.add(key)
        ei, di = split_items(en), split_items(de)
        if len(ei) < 3 or len(ei) != len(di):
            stats["item_count_differs"] += 1
            continue
        same = sum(x == y for x, y in zip(ei, di))
        if same > len(ei) * 0.5:
            stats["mostly_untranslated"] += 1
            continue
        brand = fold((r.get("brands") or "").split(",")[0].strip()) or r["code"]
        rows.append({"code": r["code"], "brand": brand, "en": en, "de": de, "ei": ei, "di": di})
        stats["kept"] += 1
    # Split by brand, so a product family never crosses from build to test.
    train, test = [], []
    for r in rows:
        h = int(hashlib.sha256(r["brand"].encode()).hexdigest(), 16) % 100
        (test if h < 25 else train).append(r)
    save(wd / "train.json", train)
    save(wd / "test.json", test)
    stats["train"], stats["test"] = len(train), len(test)
    stats["brands_shared"] = len({r["brand"] for r in train} & {r["brand"] for r in test})
    save(wd / "prep_stats.json", stats)
    print(dict(stats))


def cmd_terms(a):
    wd = Path(a.workdir)
    train = load(wd / "train.json")
    dist = collections.defaultdict(collections.Counter)
    for r in train:
        for e, d in zip(r["ei"], r["di"]):
            if 1 <= len(e.split()) <= 4 and not re.search(r"\be\s?\d", e):
                dist[e][d] += 1
    terms = []
    for e, c in dist.items():
        n = sum(c.values())
        if n < MIN_COUNT:
            continue
        top, topn = c.most_common(1)[0]
        share = topn / n
        second = c.most_common(2)[1][1] / n if len(c) > 1 else 0
        if fold(top) == fold(e):
            cls = "not_translated"
        elif share >= STABLE_SHARE:
            cls = "stable"
        elif second >= 0.20:
            cls = "split"
        else:
            cls = "scattered"
        terms.append({"en": e, "de": top, "n": n, "share": round(share, 3), "cls": cls,
                      "variants": c.most_common(5)})
    terms.sort(key=lambda t: -t["n"])
    # German nouns are capitalized: keep the form used in the source data, not the normalized one.
    for t in terms:
        t["de_surface"] = surface_form(t["de"], train)
    known = {t["en"] for t in terms}
    for t in terms:
        t["conflicts"] = overlap_conflicts(t, dist)
        t["joined_terms"] = is_joined(t["en"], known)
    save(wd / "terms.json", terms)
    print(collections.Counter(t["cls"] for t in terms), "total", len(terms))
    for t in terms[:15]:
        print(t["n"], t["share"], t["cls"], t["en"], "->", t["de"])


def surface_form(de, train):
    """Most common spelling of a normalized target as it appears in the source text."""
    pat = re.compile(r"(?<![^\W\d_])" + re.escape(de).replace("ss", "(?:ss|ß)") + r"(?![^\W\d_])", re.I)
    forms = collections.Counter()
    for r in train:
        forms.update(pat.findall(r["de"]))
    return forms.most_common(1)[0][0] if forms else de


def overlap_conflicts(term, dist):
    """Longer source terms that contain this term but are translated without its target.

    A glossary entry for "garlic" -> "Knoblauch" also fires inside "wild garlic" (Baerlauch).
    """
    out = []
    pat = re.compile(r"(?<![^\W\d_])" + re.escape(term["en"]) + r"(?![^\W\d_])")
    target = fold(term["de"])
    for longer, c in dist.items():
        if longer == term["en"] or not pat.search(longer):
            continue
        n = sum(c.values())
        top = c.most_common(1)[0][0]
        if n >= 3 and target not in fold(top):
            out.append({"en": longer, "de": top, "n": n})
    return sorted(out, key=lambda x: -x["n"])[:5]


def is_joined(en, known):
    """Parser artifact: two known terms run together because the source lacks punctuation."""
    words = en.split()
    for i in range(1, len(words)):
        if " ".join(words[:i]) in known and " ".join(words[i:]) in known:
            return True
    return False


def pick_dev(train, terms, limit, chars):
    """Greedy: choose products that cover the most stable terms, capped by characters."""
    want = {t["en"]: 0 for t in terms if t["cls"] == "stable"}
    pool = sorted(train, key=lambda r: hashlib.sha256(r["code"].encode()).hexdigest())
    chosen, used = [], 0
    for r in pool:
        gain = sum(1 for e in set(r["ei"]) if e in want and want[e] < 8)
        if gain >= 2 and used + len(r["en"]) <= chars and len(chosen) < limit:
            chosen.append(r)
            used += len(r["en"])
            for e in set(r["ei"]):
                if e in want:
                    want[e] += 1
    return chosen, used


def cmd_gate(a):
    wd = Path(a.workdir)
    train, terms = load(wd / "train.json"), load(wd / "terms.json")
    dev, used = pick_dev(train, terms, a.dev, a.chars)
    print("dev products", len(dev), "chars", used)
    dl = DeepL(wd)
    out = dl.translate([r["en"] for r in dev], "base")
    occ, hit = collections.Counter(), collections.Counter()
    tgt = {t["en"]: t["de"] for t in terms if t["cls"] == "stable"}
    for r in dev:
        for e in set(r["ei"]):
            if e in tgt:
                occ[e] += 1
                if has_term(tgt[e], out[r["en"]]):
                    hit[e] += 1
    gated, freq = {}, {}
    rows = []
    dropped = collections.Counter()
    for t in terms:
        if t["cls"] != "stable":
            continue
        n = occ[t["en"]]
        adh = hit[t["en"]] / n if n else None
        t2 = dict(t, dev_occ=n, dev_adherence=None if adh is None else round(adh, 3))
        rows.append(t2)
        if n >= GATE_MIN_OCC and adh < GATE_MAX_ADHERENCE:
            if t["joined_terms"]:
                dropped["joined_terms"] += 1
            elif t["conflicts"]:
                dropped["overlap_conflict"] += 1
            else:
                gated[t["en"]] = t["de_surface"]
    print("gate dropped", dict(dropped))
    for t in [t for t in terms if t["cls"] == "stable"][:FREQ_TOP_N]:
        freq[t["en"]] = t["de_surface"]
    save(wd / "gate.json", rows)
    save(wd / "glossary_gated.json", gated)
    save(wd / "glossary_freq.json", freq)
    measured = sum(1 for r in rows if r["dev_occ"] >= GATE_MIN_OCC)
    print("stable", len(rows), "measured", measured, "gated", len(gated), "freq", len(freq), "overlap", len(set(gated) & set(freq)))
    print("sent", dl.sent, "usage", dl.usage())


def item_match(trans, ref_items):
    t = split_items(trans)
    if len(t) != len(ref_items):
        return None
    return sum(fold(x) == fold(y) for x, y in zip(t, ref_items))


def cmd_test(a):
    wd = Path(a.workdir)
    test = load(wd / "test.json")
    random.Random(20261107).shuffle(test)
    sample, used = [], 0
    for r in test[a.start:]:
        if len(sample) >= a.test or used + len(r["en"]) > a.chars:
            break
        sample.append(r)
        used += len(r["en"])
    print("test products", len(sample), "chars per run", used)
    save(wd / "test_sample.json", sample)
    dl = DeepL(wd)
    texts = [r["en"] for r in sample]
    runs = {"base": dl.translate(texts, "base")}
    # Controls: the same request again. Changes here are not caused by a glossary.
    for i in range(2, a.repeats + 2):
        runs[f"base{i}"] = dl.translate(texts, f"base#{i}")
    for name in ("gated", "freq"):
        gl = load(wd / f"glossary_{name}.json")
        tag = "g:" + hashlib.sha256(json.dumps(gl, sort_keys=True).encode()).hexdigest()
        gid = dl.make_glossary("demo-" + name, gl)
        try:
            runs[name] = dl.translate(texts, tag, gid)
            # A second glossary run shows how much the glossary output itself varies.
            runs[name + "2"] = dl.translate(texts, tag + "#2", gid)
        finally:
            dl.drop_glossary(gid)
    save(wd / "runs.json", runs)
    print("sent", dl.sent, "usage", dl.usage())


def common_products(sample, runs):
    """Products where every run splits into the same items as the reference.

    Every arm is scored on this one set, so the totals share a denominator.
    """
    return [r for r in sample
            if all(len(split_items(runs[n][r["en"]])) == len(r["di"]) for n in runs)]


def score(common, runs, name, gl):
    """Item-level comparison of one run against the first baseline, on the common set.

    For each glossary entry, changes are split into the entry's own item ("exact")
    and longer items that contain it ("inside"), e.g. "water" inside "drinking water".
    """
    entries = {e: collections.Counter() for e in gl}
    total = collections.Counter()
    examples = []
    for r in common:
        bi = split_items(runs["base"][r["en"]])
        ai = split_items(runs[name][r["en"]])
        total["products"] += 1
        total["products_changed"] += runs["base"][r["en"]] != runs[name][r["en"]]
        for e, ref, x, y in zip(r["ei"], r["di"], bi, ai):
            b_ok, a_ok = fold(x) == fold(ref), fold(y) == fold(ref)
            total["items"] += 1
            total["ref_base"] += b_ok
            total["ref_after"] += a_ok
            if fold(x) != fold(y):
                kind = "better" if a_ok and not b_ok else "worse" if b_ok and not a_ok else "other"
                total[kind] += 1
                hit = [s for s in gl if e == s or has_term(s, e)]
                if not hit:
                    total[kind + "_no_entry"] += 1
                if kind == "worse":
                    examples.append({"en": e, "base": x, "after": y, "ref": ref, "entries": hit})
            for s in gl:
                if e == s:
                    where = "exact"
                    c = entries[s]
                    c["occ"] += 1
                    c["base_ok"] += has_term(gl[s], x)
                    c["after_ok"] += has_term(gl[s], y)
                elif has_term(s, e):
                    where = "inside"
                    entries[s]["occ_inside"] += 1
                else:
                    continue
                entries[s]["improved_" + where] += (not b_ok) and a_ok
                entries[s]["worsened_" + where] += b_ok and not a_ok
    return entries, total, examples


def decision(c):
    improved = c["improved_exact"] + c["improved_inside"]
    worsened = c["worsened_exact"] + c["worsened_inside"]
    if c["occ"] + c["occ_inside"] == 0:
        return "no data"
    if worsened > improved:
        return "remove"
    if improved > 0 and worsened == 0:
        return "keep"
    if improved == 0 and worsened == 0:
        return "no effect"
    return "human review"


ROW_KEYS = ("occ", "base_ok", "after_ok", "improved_exact", "worsened_exact",
            "occ_inside", "improved_inside", "worsened_inside")


def cmd_report(a):
    wd = Path(a.workdir)
    sample, runs = load(wd / "test_sample.json"), load(wd / "runs.json")
    common = common_products(sample, runs)
    print("products", len(sample), "common", len(common), "runs", sorted(runs))
    res = {"products": len(sample), "common_products": len(common),
           "common_items": sum(len(r["di"]) for r in common), "arms": {}}
    controls = sorted(n for n in runs if re.fullmatch(r"base\d+", n))
    for name in ("gated", "freq"):
        gl = load(wd / f"glossary_{name}.json")
        arm = {"entries": len(gl), "runs": {}}
        # The glossary runs, and the repeat baselines scored with the same entries:
        # the controls show what the same numbers look like when no glossary is applied.
        for run in [name, name + "2"] + controls:
            if run not in runs:
                continue
            entries, total, examples = score(common, runs, run, gl)
            rows = [{"en": e, "de": gl[e], **{k: c[k] for k in ROW_KEYS}, "decision": decision(c)}
                    for e, c in sorted(entries.items(), key=lambda kv: -kv[1]["occ"])]
            arm["runs"][run] = {"total": dict(total), "rows": rows,
                                "decisions": dict(collections.Counter(r["decision"] for r in rows)),
                                "worse_examples": examples}
            t = total
            print(f"{name:5} {run:7} items {t['items']} ref {t['ref_base']}->{t['ref_after']} "
                  f"better {t['better']} worse {t['worse']} other {t['other']} "
                  f"(no entry: +{t['better_no_entry']} -{t['worse_no_entry']})")
        res["arms"][name] = arm
    save(wd / "report.json", res)


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("prep"); p.add_argument("input"); p.add_argument("workdir")
    p = sp.add_parser("terms"); p.add_argument("workdir")
    p = sp.add_parser("gate"); p.add_argument("workdir"); p.add_argument("--dev", type=int, default=200); p.add_argument("--chars", type=int, default=80000)
    p = sp.add_parser("test"); p.add_argument("workdir"); p.add_argument("--test", type=int, default=150); p.add_argument("--chars", type=int, default=50000); p.add_argument("--start", type=int, default=0); p.add_argument("--repeats", type=int, default=2)
    p = sp.add_parser("report"); p.add_argument("workdir")
    a = ap.parse_args()
    {"prep": cmd_prep, "terms": cmd_terms, "gate": cmd_gate, "test": cmd_test, "report": cmd_report}[a.cmd](a)


if __name__ == "__main__":
    main()
