"""Pünktlichkeit der Züge in Deutschland fürs Netz: wie oft kam ein Zug an einem Bahnhof zu spät an?

Quelle: Deutsche Bahn, Timetables API (CC BY 4.0), monatlich gesammelt im Datensatz
https://huggingface.co/datasets/piebro/deutsche-bahn-data (monthly_processed_data/data-JJJJ-MM.parquet, je ca. 350 MB).
Die Erde-App zeigt damit bei einer ÖV-Etappe, wie pünktlich der gewählte Zug war, und warnt bei knappem Puffer.

  python3 bahn/puenktlichkeit.py holen <ordner> [monate]   lädt die letzten <monate> (Standard 3) vollständigen Monate,
                                                          prüft die SHA-256 gegen Hugging Face
  python3 bahn/puenktlichkeit.py bauen <ordner> <aus>       wertet alle data-*.parquet im Ordner aus

Ergebnis in <aus>/<stand>/<bahnhof>.json, z. B. karlsruhehbf.json:
  {"_eva": "8000191", "17020": [n, pünktlich %, 6–15 Min. %, über 15 Min. %, ausgefallen %, p80 Min.], …}
  _eva = Bahnhof-Nummer der DB (für den Link zu bahn.de; transport.opendata.ch hat für deutsche Bahnhöfe andere Nummern).
  Schlüssel = Zugnummer ohne führende Nullen (transport.opendata.ch liefert sie als journey.name, z. B. „017020“).
  Pünktlich wie bei der DB: weniger als 6 Min. zu spät. Nur Ankünfte, nur Züge mit mindestens MIN_FAHRTEN Fahrten.
und <aus>/aktuell.json: version, stand, monate, bahnhoefe, quelle (zeigt auf den neuesten Stand; zuletzt hochladen).

Bahnhof-Schlüssel (`bahnhof()`) muss genau zu `stationKey()` in www/bahn.js der Erde-App passen: klein, ä → ae, ö → oe,
ü → ue, ß → ss, ohne Akzente, nur a–z und 0–9, dann hauptbahnhof → hbf, bahnhof → bf, strasse → str. Jeder Bahnhof
bekommt eine Datei für seinen Namen und für den Namen im Fahrplan (xml_station_name, z. B. „Singen(Hohentwiel)“). So passen „Frankfurt(Main)Hbf“ (DB) und „Frankfurt (Main) Hbf“
(transport.opendata.ch) zusammen; die Bahnhof-Nummern der beiden Quellen sind verschieden.
"""
import glob
import hashlib
import json
import os
import re
import sys
import unicodedata
import urllib.request

VERSION = 1
MIN_FAHRTEN = 8
DATENSATZ = "piebro/deutsche-bahn-data"
ORDNER = "monthly_processed_data"
QUELLE = "Deutsche Bahn (CC BY 4.0), gesammelt von piebro/deutsche-bahn-data"
UA = {"User-Agent": "erde-navi-maps (github.com/thowolf/erde-navi-maps)"}


def bahnhof(name):
    s = (name or "").lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]", "", s)
    # „Berlin Hauptbahnhof“ = „Berlin Hbf“, „Schwabstraße“ = „Schwabstr.“
    return s.replace("hauptbahnhof", "hbf").replace("bahnhof", "bf").replace("strasse", "str")


def holen(ordner, monate=3):
    os.makedirs(ordner, exist_ok=True)
    url = f"https://huggingface.co/api/datasets/{DATENSATZ}/tree/main/{ORDNER}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        liste = json.load(r)
    dateien = sorted((f for f in liste if re.search(r"data-\d{4}-\d{2}\.parquet$", f["path"])), key=lambda f: f["path"])
    # Der laufende Monat ist noch nicht vollständig: nur Monate vor dem aktuellen
    from datetime import date
    jetzt = date.today().strftime("%Y-%m")
    dateien = [f for f in dateien if f["path"][-15:-8] < jetzt][-monate:]
    if not dateien:
        sys.exit("keine Monatsdateien gefunden")
    for f in dateien:
        ziel = os.path.join(ordner, os.path.basename(f["path"]))
        soll = f["lfs"]["oid"]
        # Ändert sich die Datei zwischen Liste und Download, passt die Prüfsumme nicht: dann lieber abbrechen
        quelle = f"https://huggingface.co/datasets/{DATENSATZ}/resolve/main/{f['path']}"
        h = hashlib.sha256()
        with urllib.request.urlopen(urllib.request.Request(quelle, headers=UA), timeout=600) as r, open(ziel, "wb") as aus:
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                h.update(b)
                aus.write(b)
        if h.hexdigest() != soll:
            os.remove(ziel)
            sys.exit(f"{f['path']}: SHA-256 passt nicht ({h.hexdigest()} statt {soll})")
        print(f"{f['path']}: {os.path.getsize(ziel) / 1e6:.0f} MB, SHA-256 ok")


def bauen(ordner, aus):
    import duckdb

    dateien = sorted(glob.glob(os.path.join(ordner, "data-*.parquet")))
    if not dateien:
        sys.exit(f"keine data-*.parquet in {ordner}")
    monate = [os.path.basename(d)[5:12] for d in dateien]
    stand = monate[-1]
    con = duckdb.connect()
    liste = ", ".join(f"'{d}'" for d in dateien)
    # Eine Zeile pro Halt (id); Busse (Ersatzverkehr) haben eigene Nummern, die mit Zügen zusammenfallen können
    zeilen = con.sql(f"""
        WITH halt AS (
          SELECT DISTINCT ON (id) eva, ltrim(train_number, '0') AS zug, arrival_is_canceled AS aus,
                 greatest(0, coalesce(date_diff('minute', arrival_planned_time, arrival_change_time), 0)) AS spaet
          FROM read_parquet([{liste}])
          WHERE arrival_planned_time IS NOT NULL AND train_number IS NOT NULL AND train_type <> 'Bus'
        )
        SELECT eva, zug, count(*) AS n,
               count(*) FILTER (WHERE NOT aus AND spaet < 6) AS ok,
               count(*) FILTER (WHERE NOT aus AND spaet BETWEEN 6 AND 15) AS mittel,
               count(*) FILTER (WHERE NOT aus AND spaet > 15) AS viel,
               count(*) FILTER (WHERE aus) AS ausfall,
               coalesce(quantile_disc(spaet, 0.8) FILTER (WHERE NOT aus), 0) AS p80
        FROM halt GROUP BY ALL HAVING count(*) >= {MIN_FAHRTEN}
    """).fetchall()
    namen = {}
    for eva, a, b in con.sql(f"SELECT DISTINCT eva, station_name, xml_station_name FROM read_parquet([{liste}])").fetchall():
        namen.setdefault(eva, set()).update(k for k in (bahnhof(a), bahnhof(b)) if k)
    proEva = {}
    for eva, zug, n, ok, mittel, viel, ausfall, p80 in zeilen:
        if not zug:
            continue
        pz = lambda x: round(100 * x / n)  # noqa: E731
        proEva.setdefault(eva, {})[zug] = [n, pz(ok), pz(mittel), pz(viel), pz(ausfall), int(p80)]
    bahnhoefe = {}
    # Mehrere Bahnhöfe mit gleichem Namen (z. B. Berlin Hbf, Berlin Hbf (tief), Berlin Hbf (S-Bahn)): zuerst der
    # Hauptbahnhof (DB-Nummern ab 8070000 sind Teilbahnhöfe wie „tief“ oder S-Bahn), dann der mit den meisten Halten;
    # seine Nummer gilt für den Link
    reihe = lambda e: (int(e[0]) >= 8070000, -sum(z[0] for z in e[1].values()))  # noqa: E731
    for eva, zuege in sorted(proEva.items(), key=reihe):
        for b in namen.get(eva, ()):
            d = bahnhoefe.setdefault(b, {"_eva": eva.lstrip("0")})
            for zug, werte in zuege.items():
                d.setdefault(zug, werte)
    ziel = os.path.join(aus, stand)
    os.makedirs(ziel, exist_ok=True)
    for b, zuege in bahnhoefe.items():
        with open(os.path.join(ziel, f"{b}.json"), "w") as f:
            json.dump(zuege, f, separators=(",", ":"), sort_keys=True)
    with open(os.path.join(aus, "aktuell.json"), "w") as f:
        json.dump({"version": VERSION, "stand": stand, "monate": monate, "bahnhoefe": len(bahnhoefe),
                   "zuege": len(zeilen), "quelle": QUELLE}, f, ensure_ascii=False)
    print(f"Stand {stand} ({', '.join(monate)}): {len(bahnhoefe)} Bahnhöfe, {len(zeilen)} Zug-Bahnhof-Paare")


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "holen":
        holen(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 3)
    elif len(sys.argv) == 4 and sys.argv[1] == "bauen":
        bauen(sys.argv[2], sys.argv[3])
    else:
        sys.exit(__doc__)
