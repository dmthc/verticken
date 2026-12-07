#!/usr/bin/env python3
"""Baut die komprimierte Buchdatenbank für das Claude-Artefakt (Format 2).

Aufruf: python3 tools/pack_artifact2.py OL_DATA_ORDNER DNB_TSV AUSGABE_ORDNER

Quellen: Open Library (data/isbn/*.tsv aus build_db.py) und Deutsche Nationalbibliothek (build_dnb.py).
Alle ISBNs 978/979 (ohne 979-0). Bei doppelten ISBNs gewinnt der DNB-Titel.
Jede Datei ist zlib-komprimiert und Base64-kodiert (reiner Text, im Browser per DecompressionStream lesbar).
    rows/NNN.txt  – Bücher nach ISBN sortiert, spaltenweise: Zeile 1 ISBN-Abstände (base36, Komma),
                    dann n Zeilen Jahr, n Zeilen Autor, n Zeilen Titel
    words/NNN.txt – Suchwort \t Zeilennummern als Abstände (base36)
    meta.json     – Erste ISBN je rows-Datei, Anzahl, Stand (unkomprimiert)
"""
import base64, datetime, json, math, os, re, sys, zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_db import tokens  # gleiche Wortzerlegung wie in der App

CTRL = re.compile(r"[\x00-\x1f\x7f�​-‏  ﻿]")
SRC, DNB, OUT = sys.argv[1], sys.argv[2], sys.argv[3]
SHARDS, BASE, MAX_ROW_FILES = 256, 9780000000000, 200
OK = lambda i: i.startswith(("978", "979")) and not i.startswith("9790")  # 979-0 = Noten (ISMN)
TITLE, AUTHOR = int(os.environ.get("TITLE_LEN", 40)), int(os.environ.get("AUTHOR_LEN", 25))
PUBL = int(os.environ.get("PUB_LEN", 18))
os.makedirs(OUT + "/rows", exist_ok=True)
os.makedirs(OUT + "/words", exist_ok=True)


# Verlagswörter ohne Suchwert (Verlag steht im Index, damit z. B. "Alpmann Schmidt" vom Buchrücken hilft)
PUB_STOP = set("verlag verlags verlagsgesellschaft verlagsges gmbh mbh juristische lehrgange lehrgaenge auflage buchverlag druck edition".split())


def b36(n):
    d, s = "0123456789abcdefghijklmnopqrstuvwxyz", ""
    while True:
        n, r = divmod(n, 36)
        s = d[r] + s
        if not n:
            return s


def cl(s, n):
    return CTRL.sub("", s or "")[:n].strip()


def dnb_author(a):
    # "Robert E. Rothenberg. Übers. von Gertrud Gollmann" -> "Robert E. Rothenberg"
    a = re.sub(r"^(?:(?:hrsg|hg|bearb|übers|ausgew|eingel)\.?\s+(?:von|v\.)\s+|von\s+|(?:dr|prof)\.\s*(?:med\.|phil\.|rer\.\s*nat\.)?\s*)+", "", a, flags=re.I)
    return re.split(r"(?<=[a-zäöüß]{2})\.\s|\s+/\s|;|\[", a)[0].strip(" .,:")


def put(path, text):
    with open(path, "w", encoding="ascii") as fh:
        fh.write(base64.b64encode(zlib.compress(text.encode("utf-8"), 9)).decode("ascii"))


recs = {}
n_ol = n_dnb = n_both = 0
for f in os.listdir(SRC + "/isbn"):
    for line in open(SRC + "/isbn/" + f, encoding="utf-8"):
        p = line.rstrip("\n").split("\t")
        if OK(p[0]):
            recs[int(p[0])] = [p[1], p[2].split(",")[0] if len(p) > 2 else "", p[3] if len(p) > 3 else "", p[4] if len(p) > 4 else ""]
            n_ol += 1
extra, groups = {}, {}
for line in open(DNB, encoding="utf-8"):
    p = line.rstrip("\n").split("\t")
    if len(p) < 4 or not OK(p[0]):
        continue
    k = int(p[0])
    p[2] = dnb_author(p[2])
    n_dnb += 1
    g = groups.setdefault(k, {}).setdefault(p[1], [0, "", "", set(), set(), set()])
    g[0] += 1
    g[1] = g[1] or p[2]
    g[2] = g[2] or (p[4] if len(p) > 4 else "")
    if p[3]: g[3].add(p[3])
    if len(p) > 5: g[4].update(filter(None, p[5].split(",")))
    if len(p) > 6 and p[6]: g[5].add(p[6])
# Je ISBN den häufigsten DNB-Titel nehmen (manche ISBNs wurden für mehrere Bücher vergeben);
# Reihennummer und Preis nur von diesem Titel, Jahr = frühestes, Anzahl = Auflagen
for k, gs in groups.items():
    t, (cnt, a, pub, ys, sn, pr) = max(gs.items(), key=lambda kv: kv[1][0])
    old = recs.get(k)
    if old:
        n_both += 1
        recs[k] = [t, a or old[1], min(ys) if ys else old[2], pub or old[3]]
    else:
        recs[k] = [t, a, min(ys) if ys else "", pub]
    extra[k] = [sn, pr, cnt]
groups = None
n_online = 0
if os.path.exists(DNB + ".online"):
    for line in open(DNB + ".online"):
        if recs.pop(int(line), None):
            n_online += 1
print(f"E-Books entfernt: {n_online:,}", flush=True)
print(f"Open Library: {n_ol:,}  DNB: {n_dnb:,}  in beiden: {n_both:,}  zusammen: {len(recs):,}", flush=True)

keys = sorted(recs)
chunk = max(20000, math.ceil(len(keys) / MAX_ROW_FILES / 1000) * 1000)
firsts, index = [], {}
for c in range(0, len(keys), chunk):
    part = keys[c:c + chunk]
    firsts.append(str(part[0]))
    prev, deltas, ys, aus, tis, pbs, sns, prs, cns = BASE, [], [], [], [], [], [], [], []
    for j, isbn in enumerate(part):
        t, a, y, pub = recs[isbn]
        deltas.append(b36(isbn - prev))
        ys.append(y)
        aus.append(cl(a, AUTHOR))
        tis.append(cl(t, TITLE))
        pbs.append(cl(re.sub(r"\s*(?:verlag(?:sgesellschaft)?|verl\.|gmbh|mbh|& co\.?|kg|ag)\b\.?", " ", pub, flags=re.I).strip(" ,.;:"), PUBL))
        ex = extra.get(isbn)
        sns.append(",".join(sorted(ex[0])[:3]) if ex else "")
        prs.append(",".join(sorted(ex[1])[:3]) if ex else "")
        cns.append(str(ex[2]) if ex and ex[2] > 1 else "")
        prev = isbn
        row = c + j
        nums = {"n" + x for x in (ex[0] if ex else ())}  # Reihennummer suchbar als "n7627"
        for w in set(tokens(t)) | set(tokens(a)[:4]) | set([x for x in tokens(pub) if x not in PUB_STOP][:2]) | nums:
            index.setdefault(w, []).append(row)
    # spaltenweise: 1 Zeile ISBN-Abstände, dann je n Zeilen Jahr, Autor, Titel (komprimiert besser)
    lines = [",".join(deltas)] + ys + aus + tis + pbs + sns + prs + cns  # Verlag am Ende (ältere Apps lesen nur bis Titel)
    put(f"{OUT}/rows/{c // chunk:03d}.txt", "\n".join(lines) + "\n")
recs = None

shards = {}
for w, rows in index.items():
    prev, parts = 0, []
    for r in rows:  # schon aufsteigend
        parts.append(b36(r - prev))
        prev = r
    shards.setdefault(zlib.crc32(w.encode()) % SHARDS, []).append(w + "\t" + ",".join(parts))
for k in range(SHARDS):
    lines = sorted(shards.get(k, []))
    put(f"{OUT}/words/{k:03d}.txt", "\n".join(lines) + "\n")

meta = {"v": 3, "base": BASE, "pub": True, "ext": True, "enc": "zlib-base64", "records": len(keys), "chunk": chunk, "shards": SHARDS, "firsts": firsts,
        "source": "Open Library und der Deutschen Nationalbibliothek",
        "built": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")}
json.dump(meta, open(OUT + "/meta.json", "w"))
tot = sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(OUT) for f in fs)
nfiles = sum(len(fs) for _, _, fs in os.walk(OUT))
print(f"Bücher: {len(keys):,}  Dateien: {nfiles}  Größe: {tot / 1e6:.1f} MB", flush=True)
