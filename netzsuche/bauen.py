"""Suchindex fürs Netz: dieselben Suchdaten wie für Erde Navi offline, aber als viele kleine Dateien auf dem CDN,
damit ein Server (Erde-MCP-Server der Erde-App) und die Erde-App Orte und POIs in der Schweiz, Österreich und Deutschland
findet, ohne eine ganze Region zu laden und ohne fremden Suchdienst. Dazu Länder ohne Kartenpakete (Italien, Frankreich)
nur mit Orten und POIs, gesammelt von ausland.py.

  python3 netzsuche/bauen.py <ordner mit *.suche.gz> <aus>

Ergebnis in <aus>/<stand>/:
  <schlüssel>.json.gz   JSON-Liste aller Einträge, deren Name ein Wort mit diesem Anfang enthält
  index.json            version, stand, regionen, schluessel_laenge, anzahl, zu_haeufig,
                        gebiete (pro Region der Rahmen [west, süd, ost, nord] in Grad: Leser fragen den Index nur
                        für Punkte darin) und staende (Datenstand pro Region)
und <aus>/aktuell.json (zeigt auf den neuesten Stand; zuletzt hochladen).

Schlüssel: jedes Wort des vereinfachten Namens (wie in suche.py: klein, ohne Akzente, ß → ss), nur a–z und 0–9,
die ersten 4 Zeichen; kürzere Wörter (2–3 Zeichen) als ganzes Wort. Zusatz (PLZ, Ort) zählt nicht als Schlüssel,
nur zum Filtern beim Suchen, sonst würde z. B. „bern“ jede Strasse in Bern enthalten.

Eintrag: [name, zusatz, art, typ, lat, lon, rang, region, info]
  art 0 = Ort, 1 = POI, 2 = Strasse; lat/lon in 1e-5 Grad; info = Öffnungszeiten, Webseite, Telefon (falls bekannt)
Kartendaten © OpenStreetMap-Mitwirkende (ODbL).
"""
import glob
import gzip
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "werkzeug"))
from suche import vereinfache  # noqa: E402

VERSION = 1
LAENGE = 4
# Schlüssel mit mehr Einträgen fallen weg (z. B. „de“, „la“, „stra“ von „Berliner Straße“): Die Suche nimmt dann ein
# anderes Wort der Anfrage. Liste in index.json (zu_haeufig), damit der Server weiss, dass er sie nicht laden muss.
HOECHSTENS = 15000
INFO = ("opening_hours", "website", "contact:website", "phone", "contact:phone")
WORT = re.compile(r"[a-z0-9]+")


def schluessel(name):
    keys = set()
    for w in WORT.findall(vereinfache(name)):
        if len(w) >= LAENGE:
            keys.add(w[:LAENGE])
        elif len(w) >= 2:
            keys.add(w)
    return keys


def bauen(ein, aus):
    dateien = sorted(glob.glob(os.path.join(ein, "*.suche.gz")))
    if not dateien:
        sys.exit(f"keine *.suche.gz in {ein}")
    tmp = tempfile.mkdtemp()
    sammel = sqlite3.connect(os.path.join(tmp, "netz.db"))
    sammel.executescript("pragma journal_mode = off; pragma synchronous = off; create table p(k text, e text);")
    staende, regionen, anzahl = set(), [], 0
    gebiete, stand_von = {}, {}
    for datei in dateien:
        db_pfad = os.path.join(tmp, "region.db")
        with gzip.open(datei, "rb") as g, open(db_pfad, "wb") as f:
            shutil.copyfileobj(g, f, 1 << 20)
        db = sqlite3.connect(db_pfad)
        meta = dict(db.execute("select k, v from meta"))
        region = meta.get("region") or os.path.basename(datei).split(".")[0]
        staende.add(meta.get("stand", ""))
        regionen.append(region)
        stand_von[region] = meta.get("stand", "")
        # Rahmen aus den Orten (POIs liegen darin), etwas grösser, damit Grenzorte dazugehören
        r = db.execute("select min(lat), min(lon), max(lat), max(lon) from ort where art = 0").fetchone()
        if r and r[0] is not None:
            gebiete[region] = [round(r[1] / 1e5 - 0.05, 2), round(r[0] / 1e5 - 0.05, 2),
                               round(r[3] / 1e5 + 0.05, 2), round(r[2] / 1e5 + 0.05, 2)]
        hat_info = db.execute("select 1 from sqlite_master where name = 'info'").fetchone() is not None
        sql = ("select o.id, o.art, o.typ, o.name, o.zusatz, o.lat, o.lon, o.rang, "
               + ("i.tags" if hat_info else "null")
               + " from ort o" + (" left join info i on i.id = o.id" if hat_info else "") + " where o.name <> ''")
        zeilen = []
        for _id, art, typ, name, zus, la, lo, rang, tags in db.execute(sql):
            info = {}
            if tags:
                t = json.loads(tags)
                info = {k: t[k] for k in INFO if t.get(k)}
            e = json.dumps([name, zus or "", art, typ or "", la, lo, rang or 0, region] + ([info] if info else []),
                           ensure_ascii=False, separators=(",", ":"))
            for k in schluessel(name):
                zeilen.append((k, e))
            anzahl += 1
            if len(zeilen) > 200000:
                sammel.executemany("insert into p values(?,?)", zeilen)
                zeilen = []
        sammel.executemany("insert into p values(?,?)", zeilen)
        sammel.commit()
        db.close()
        os.remove(db_pfad)
        print(f"{region:6} gelesen")

    stand = max(staende)
    ziel = os.path.join(aus, stand)
    os.makedirs(ziel, exist_ok=True)
    dateien_n, groesste = 0, (0, "")

    def schreibe(k, liste):
        nonlocal dateien_n, groesste
        daten = ("[" + ",".join(liste) + "]").encode()
        with gzip.GzipFile(os.path.join(ziel, f"{k}.json.gz"), "wb", compresslevel=9, mtime=0) as g:
            g.write(daten)
        dateien_n += 1
        groesste = max(groesste, (len(daten), k))

    zu_haeufig = [k for (k,) in sammel.execute("select k from p group by k having count(*) > ? order by k", (HOECHSTENS,))]
    sammel.execute("create temp table weg(k text primary key)")
    sammel.executemany("insert into weg values(?)", [(k,) for k in zu_haeufig])
    k0, liste = None, []
    for k, e in sammel.execute("select k, e from p where k not in (select k from weg) order by k"):
        if k != k0 and liste:
            schreibe(k0, liste)
            liste = []
        k0 = k
        liste.append(e)
    if liste:
        schreibe(k0, liste)
    sammel.close()
    shutil.rmtree(tmp)

    index = {"version": VERSION, "stand": stand, "regionen": regionen, "schluessel_laenge": LAENGE,
             "anzahl": anzahl, "dateien": dateien_n, "zu_haeufig": zu_haeufig, "gebiete": gebiete, "staende": stand_von,
             "quelle": "© OpenStreetMap-Mitwirkende (ODbL)"}
    json.dump(index, open(os.path.join(ziel, "index.json"), "w", encoding="utf-8"), ensure_ascii=False)
    json.dump({"version": VERSION, "stand": stand, "pfad": f"{stand}/"},
              open(os.path.join(aus, "aktuell.json"), "w", encoding="utf-8"))
    print(f"{anzahl} Einträge, {dateien_n} Dateien, grösste {groesste[1]} mit {groesste[0] / 1e6:.1f} MB entpackt, "
          f"zu häufig: {' '.join(zu_haeufig)}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    bauen(sys.argv[1], sys.argv[2])
