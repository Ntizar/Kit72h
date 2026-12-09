#!/usr/bin/env python3
"""Snapshot estático semanal de los recursos de emergencia de España para /zona/.

Descarga de Overpass (OpenStreetMap, ODbL) las 4 capas de la zona y escribe GeoJSON
compacto por capa en data/zona/. Pensado para cron: los Overpass públicos limitan
(429) o bloquean por IP, así que reintenta con espera larga. kumi.systems es el
único mirror público que sirve España de forma fiable desde la VM (.de da 406,
.fr solo whitelist, .ch es Suiza).

El navegador (/zona/, js/zona.js) carga estos ficheros estáticos y filtra por radio
en el cliente: cero Overpass por visita. Conserva ficha rica (nombre, dirección,
teléfono, horario) y enlace a la fuente OSM.

Uso: python3 scripts/zona-snapshot.py [dir_salida]
  dir_salida por defecto: data/zona/ del repo.
Logs a stderr. Sin claves. stdlib. Exit 0 si 4/4 capas, 2 si incompleto.
"""
import sys, json, time, urllib.request, urllib.error, urllib.parse, pathlib, gzip, datetime

BBOX = "27.0,-19.0,44.5,5.0"  # toda España, Canarias y Baleares
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
ENDPOINTS = ["https://overpass.kumi.systems/api/interpreter"]
BACKOFF = [30, 60, 120, 240, 480]  # espera entre reintentos cuando limita
CATS = {
    "sanidad": [("amenity", "hospital"), ("amenity", "clinic"), ("amenity", "doctors")],
    "farmacias": [("amenity", "pharmacy")],
    "emergencias": [("amenity", "police"), ("emergency", "fire_station")],
    "refugios": [("amenity", "shelter"), ("emergency", "assembly_point"), ("office", "civil_defence")],
}
# tags que se conservan: clasificar + ficha rica del popup
KEEP = ["amenity", "emergency", "office", "name", "operator", "addr:street",
        "addr:housenumber", "addr:postcode", "phone", "contact:phone",
        "opening_hours", "shelter_type"]


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def query(filtros):
    p = []
    for k, v in filtros:
        p.append(f'node["{k}"="{v}"]({BBOX});')
        p.append(f'way["{k}"="{v}"]({BBOX});')
    return "[out:json][timeout:120];(\n" + "\n".join(p) + "\n);out tags center;"


def fetch(filtros):
    data = urllib.parse.urlencode({"data": query(filtros)}).encode()
    for ep in ENDPOINTS:
        for i, espera in enumerate([0] + BACKOFF):
            if espera:
                log(f"   limitó; espero {espera}s (intento {i+1})…")
                time.sleep(espera)
            t0 = time.time()
            try:
                req = urllib.request.Request(ep, data=data, method="POST", headers={
                    "User-Agent": UA, "Accept": "*/*",
                    "Content-Type": "application/x-www-form-urlencoded"})
                body = urllib.request.urlopen(req, timeout=150).read()
                els = json.loads(body).get("elements", [])  # no-JSON => 429/página
                log(f"   OK {ep.split('/')[2]} {time.time()-t0:.0f}s {len(els)} elems {len(body)/1e6:.2f}MB")
                return els
            except urllib.error.HTTPError as e:
                log(f"   HTTP{e.code} {time.time()-t0:.0f}s {e.read().decode(errors='replace')[:80]}")
            except Exception as e:
                log(f"   {type(e).__name__} {time.time()-t0:.0f}s {str(e)[:80]}")
    return None


def compact(els, cat):
    feats = []
    for e in els:
        lat = e.get("lat") or e.get("center", {}).get("lat")
        lon = e.get("lon") or e.get("center", {}).get("lon")
        if lat is None or lon is None:
            continue
        t = e.get("tags", {})
        p = {k: t[k] for k in KEEP if k in t}
        p["c"] = cat
        p["_o"] = ("n" if e.get("type") == "node" else "w") + str(e.get("id", ""))
        feats.append({"type": "Feature",
                      "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
                      "properties": p})
    return feats


def main():
    repo = pathlib.Path(__file__).resolve().parent.parent
    out = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else repo / "data" / "zona"
    out.mkdir(parents=True, exist_ok=True)
    total, ok, counts = 0, 0, {}
    for cat, filtros in CATS.items():
        log(f"== {cat} ==")
        els = fetch(filtros)
        if not els:
            log(f"   {cat}: SIN DATOS tras reintentos (se conserva el snapshot previo)")
            continue
        feats = compact(els, cat)
        if not feats:
            log(f"   {cat}: respuesta vacía (se conserva el snapshot previo)")
            continue
        # No clobbear un snapshot bueno con uno mucho menor (respuesta parcial/vacía).
        prev = out / f"{cat}.geojson"
        if prev.exists():
            try:
                n_prev = len(json.loads(prev.read_text()).get("features", []))
                if n_prev > 100 and len(feats) < n_prev * 0.5:
                    log(f"   {cat}: {len(feats)} << previo {n_prev}; conservo el previo (sospechoso)")
                    continue
            except Exception:
                pass
        s = json.dumps({"type": "FeatureCollection", "features": feats},
                       ensure_ascii=False, separators=(",", ":"))
        (out / f"{cat}.geojson").write_text(s)
        (out / f"{cat}.geojson.gz").write_bytes(gzip.compress(s.encode(), 9))
        log(f"   -> {cat}.geojson {len(feats)} puntos {len(s)/1e6:.2f}MB raw")
        counts[cat] = len(feats); total += len(feats); ok += 1
        time.sleep(15)  # cortesía entre capas
    meta = {"generado": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "fuente": "OpenStreetMap (ODbL) vía Overpass", "capas": counts, "total": total}
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    log(f"TOTAL {total} puntos en {ok}/4 capas -> {out}")
    sys.exit(0 if ok == 4 else 2)


if __name__ == "__main__":
    main()
