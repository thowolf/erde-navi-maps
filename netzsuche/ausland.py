"""Suchdaten fürs Netz aus einem Land ohne Kartenpakete (zuerst Italien und Frankreich): nur Orte und POIs mit Namen,
keine Strassen und Adressen (Tom, 1.12.2026: „nur Index, keine Karten“, damit R2 unter 10 GB bleibt).

  python3 netzsuche/ausland.py <auszug.osm.pbf> <kürzel> <aus.suche.gz> [stand]

Der Auszug ist vorher mit osmium tags-filter verkleinert (siehe .github/workflows/netzsuche.yml). Gesammelt wird mit
suche.py (gleiche Orte, POIs und Zusatzangaben wie für Erde Navi). Ergebnis ist eine Suchdatei im Format von
suche.py (meta, ort, info; ohne Volltextindex und ohne Hausnummern), die bauen.py zusammen mit den Regionen der
Kartenpakete liest.

Zusatz: Viele POIs im Ausland haben keine Adresse. Dann steht der nächste Ort (Stadt, Kleinstadt, Dorf bis etwa 10 km)
als Zusatz da, bei Dörfern und Weilern die nächste Stadt, damit gleiche Namen unterscheidbar bleiben.
Kartendaten © OpenStreetMap-Mitwirkende (ODbL).
"""
import gzip
import math
import os
import shutil
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "werkzeug"))
import suche  # noqa: E402

ZELLE = 10_000  # 0,1 Grad in 1e-5 Grad
WEIT = 0.1 * 1e5  # höchstens etwa 10 km (in 1e-5 Grad, grob)
# Bezug für den Zusatz: grössere Orte für Orte, auch Dörfer für POIs
BEZUG_ORT = {"city", "town"}
BEZUG_POI = {"city", "town", "village", "suburb"}


def raster(punkte):
    r = {}
    for p in punkte:
        r.setdefault((p[1] // ZELLE, p[2] // ZELLE), []).append(p)
    return r


def naechster(r, lat, lon):
    """Name des nächsten Orts im Raster bis WEIT (leer, wenn keiner)."""
    zy, zx = lat // ZELLE, lon // ZELLE
    best, bd = None, WEIT * WEIT
    k = math.cos(math.radians(lat / 1e5))
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            for p in r.get((zy + dy, zx + dx), ()):
                d = (p[1] - lat) ** 2 + ((p[2] - lon) * k) ** 2
                if d < bd:
                    best, bd = p, d
    return best[0] if best else ""


def ausland(pbf, kuerzel, aus, stand=""):
    tmp = tempfile.mkdtemp()
    sammlung = os.path.join(tmp, "sammlung.db")
    suche.sammeln(pbf, sammlung)
    ein = sqlite3.connect(sammlung)
    orte = ein.execute("select typ, name, lat, lon from obj where art = 0 and name <> ''").fetchall()
    bezug_ort = raster([(n, la, lo) for t, n, la, lo in orte if t in BEZUG_ORT])
    bezug_poi = raster([(n, la, lo) for t, n, la, lo in orte if t in BEZUG_POI])

    db_pfad = os.path.join(tmp, "land.db")
    db = sqlite3.connect(db_pfad)
    db.executescript("""
        pragma journal_mode = off; pragma synchronous = off;
        create table meta(k text primary key, v text);
        create table ort(id integer primary key, art int, typ text, name text, zusatz text, lat int, lon int, rang int);
        create table info(id integer primary key, tags text);
    """)
    db.executemany("insert into meta values(?,?)",
                   [("version", str(suche.VERSION)), ("region", kuerzel), ("stand", stand), ("nur", "orte,pois")])
    n = {0: 0, 1: 0}
    zeilen, infos = [], []
    for art, typ, name, zus, la, lo, rang, info in ein.execute(
            "select art, typ, name, zusatz, lat, lon, rang, info from obj where name <> '' and art in (0, 1)"):
        zus = (zus or "").strip()
        if art == 0:
            if typ not in BEZUG_ORT:
                zus = naechster(bezug_ort, la, lo)
        elif not any(c.isalpha() for c in zus):
            # nur Postleitzahl oder gar nichts: nächster Ort dazu
            ort = naechster(bezug_poi, la, lo)
            zus = " ".join(x for x in (zus, ort) if x)
        i = n[0] + n[1] + 1
        n[art] += 1
        zeilen.append((i, art, typ, name, zus, la, lo, rang))
        if info:
            infos.append((i, info))
        if len(zeilen) > 200_000:
            db.executemany("insert into ort values(?,?,?,?,?,?,?,?)", zeilen)
            db.executemany("insert into info values(?,?)", infos)
            zeilen, infos = [], []
    db.executemany("insert into ort values(?,?,?,?,?,?,?,?)", zeilen)
    db.executemany("insert into info values(?,?)", infos)
    db.commit()
    db.close()
    ein.close()
    with open(db_pfad, "rb") as f, gzip.GzipFile(aus, "wb", compresslevel=6, mtime=0) as g:
        shutil.copyfileobj(f, g, 1 << 20)
    shutil.rmtree(tmp)
    print(f"{kuerzel}: {n[0]} Orte, {n[1]} POIs, {os.path.getsize(aus) / 1e6:.0f} MB")


if __name__ == "__main__":
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    ausland(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else "")
