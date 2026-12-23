#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Kit72h — verificar-sitio: el gate de calidad ANTES de pushear.

POR QUÉ EXISTE
--------------
El 2026-10-02 se desplegó a producción una ficha de kit que era, literalmente,
la home entera copiada: 0 secciones, 0 productos y 0 enlaces de compra. El
`curl` devolvía 200 y nadie se enteró hasta verlo con los ojos. Este script
caza ese fallo (y toda la familia) sin depender de mirar la web a mano.

QUÉ VALIDA (ERROR = bloquea el commit/deploy; AVISO = informa)
-------------------------------------------------------------
 1. JSON de datos coherente: kits.json (esquema por kit), blog.json.
 2. Cruce bidireccional: kit/<slug>/ ↔ kits.json ↔ sitemap.xml.
 3. Cada kit de kits.json tiene contenido real: >=1 sección, cada sección
    con items, cada item con producto/descripcion/precio y con enlace de
    compra (afiliado o búsqueda) con el tag de afiliado correcto.
 4. Cada kit/<slug>/index.html generado es una FICHA de verdad:
    section.ficha + ficha-cab + volver + >=1 seccion-kit + barra-progreso +
    al menos un enlace Amazon; y NO contiene marcadores de la home
    (hero-arte, kpro-banner, starlink-banner-wrap, ticker) → caza la
    «home copiada dentro del kit».
 5. Estructura HTML común de las páginas publicadas: ubar + site-header +
    main + footer.
 6. Versión CSS/JS: un ÚNICO valor en todas las páginas publicadas y sin
    etiquetas rotas (`ui.js?v=...` sin `"></script>`).
 7. JSON-LD: parsea y sin dobles llaves `{{`; ItemList sin rutas muertas.
 8. Enlaces internos /kit/<slug>/ de la home (index.html + ui.js) existen.
 9. blog.json: ninguna entrada sin `cuerpo` (evita el `<div>undefined</div>`).
10. Guardia de privacidad: ningún término vetado en el sitio publicable.
12. Auditoría de enlaces: el ASIN de cada item es el producto anunciado
    (consume data/auditoria-enlaces.json de scripts/auditar-enlaces.py).
13. Cielo despejado: ninguna promesa de cobertura satelital en el escenario
    «sin visión de cielo» (el SOS del inReach exige cielo despejado).
14. Overlays de idioma: cada `data/i18n/contenido/<lang>.json` conserva `kits`
    y `blog`, y los items traducidos cuadran con kits.json.

Uso:
  python scripts/verificar-sitio.py            # informe + exit 1 si hay ERROR
  python scripts/verificar-sitio.py --solo-kit kit-kit-profesional
  python scripts/verificar-sitio.py --aviso-error   # trata AVISOs como ERROR
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
TAG = "kit72h-21"
BASE = "https://kit72h.com"

# Rutas publicables (espejo de .github/workflows/pages.yml, paso allowlist).
PUBLICADAS = ["index.html"]
for carpeta in ("kit", "blog", "fuentes", "zona", "noticias"):
    PUBLICADAS.append(carpeta)

# Marcadores de la HOME que NUNCA deben aparecer dentro de una ficha de kit.
MARCADORES_HOME = [
    ("hero-arte", 'bloque hero de la home'),
    ("kpro-banner", 'banner del kit PRO de la home'),
    ("starlink-banner-wrap", 'banner de Starlink de la home'),
    ('class="ticker"', 'ticker de la home'),
    ("bloque-lista", 'lista de bloques de la home'),
]

# Términos que no pueden viajar al sitio público (igual que el guardia del CI).
VETADOS = [
    r"david[ ._-]?antizar",
    r"d_ant\b",
    r"mastermind\.local",
    r"C:[/\\]Users[/\\]d_ant",
]

errores: list[str] = []
avisos: list[str] = []


def err(msg: str) -> None:
    errores.append(msg)


def avi(msg: str) -> None:
    avisos.append(msg)


def htmls_publicadas(raiz: Path) -> list[Path]:
    """Todas las páginas HTML que entran al artefacto publicado."""
    out: list[Path] = []
    if (raiz / "index.html").exists():
        out.append(raiz / "index.html")
    for carpeta in ("kit", "blog", "fuentes", "zona", "noticias"):
        d = raiz / carpeta
        if d.is_dir():
            out.extend(sorted(d.rglob("*.html")))
    # Mercados: toda carpeta de primer nivel declarada en data/mercados.json
    mercados = []
    try:
        d = json.loads((raiz / "data" / "mercados.json").read_text(encoding="utf-8"))
        mercados = [m["ruta"].strip("/") for m in d.get("mercados", [])
                    if m.get("ruta", "/") != "/"]
    except (OSError, json.JSONDecodeError, KeyError):
        pass
    for carpeta in mercados:
        d = raiz / carpeta
        if d.is_dir():
            out.extend(sorted(d.rglob("*.html")))
    return out


def leer(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="ignore")


# ─────────────────────────── 1-3. Datos y contenido ───────────────────────────

def validar_kits_json(raiz: Path) -> list[dict]:
    p = raiz / "data" / "kits.json"
    if not p.exists():
        err("no existe data/kits.json")
        return []
    try:
        data = json.loads(leer(p))
    except json.JSONDecodeError as e:
        err(f"data/kits.json no parsea: {e}")
        return []

    kits = data.get("kits", [])
    if not kits:
        err("data/kits.json no tiene 'kits'")
        return []

    campos = ("id", "titulo", "slug", "icono", "resumen", "secciones",
              "paraQuien", "paraQuien_no", "coste_total")
    vistos: set[str] = set()
    for k in kits:
        slug = k.get("slug", "?")
        for c in campos:
            if not k.get(c):
                err(f"kit '{slug}': falta el campo obligatorio '{c}'")

        if slug in vistos:
            err(f"slug duplicado en kits.json: '{slug}'")
        vistos.add(slug)

        secciones = k.get("secciones") or []
        if not secciones:
            err(f"kit '{slug}': sin secciones (ficha vacía = página rota)")
            continue
        total_items = 0
        for si, s in enumerate(secciones, 1):
            if not s.get("titulo"):
                err(f"kit '{slug}' secc.{si}: sin título")
            items = s.get("items") or []
            if not items:
                err(f"kit '{slug}' secc.{si}: sin items")
                continue
            for it in items:
                total_items += 1
                prod = (it.get("producto") or "").strip()
                if not prod:
                    err(f"kit '{slug}' secc.{si}: item sin 'producto'")
                if not (it.get("descripcion") or "").strip():
                    avi(f"kit '{slug}' secc.{si} '{prod[:40]}': item sin descripción")
                if not (it.get("precio_aprox") or "").strip():
                    avi(f"kit '{slug}' secc.{si} '{prod[:40]}': item sin precio_aprox")
                enlace = it.get("afiliado") or it.get("busqueda")
                if not enlace and not it.get("sin_enlace"):
                    # Hay items legítimamente no comprables (medicación con receta,
                    # acuerdos, consejos). El render los pinta como «no se compra
                    # online». No es un error; el invariante real está en la ficha
                    # (debe tener compra), que se valida en validar_ficha_generada.
                    avi(f"kit '{slug}' secc.{si} '{prod[:40]}': item sin enlace "
                        f"(consejo/no comprable — marcar 'sin_enlace': true)")
                elif enlace and "amazon." in enlace and "tag=" not in enlace:
                    # El dato lleva el tag de reserva; el render pone el de la
                    # sección. Aquí solo se exige que exista alguno.
                    err(f"kit '{slug}' secc.{si} '{prod[:40]}': enlace de Amazon sin tag=")
        # Un kit debe ser comprable: si casi nada tiene enlace, es media página.
        con_enlace = sum(1 for s in secciones for it in (s.get("items") or [])
                         if it.get("afiliado") or it.get("busqueda"))
        if total_items and con_enlace == 0:
            err(f"kit '{slug}': ninguna sección tiene enlace de compra")
        elif total_items and con_enlace / total_items < 0.3:
            avi(f"kit '{slug}': solo {con_enlace}/{total_items} items con enlace "
                f"(<30%) — ¿kit poco comprable?")
        if total_items == 0:
            err(f"kit '{slug}': 0 items en todas las secciones")
    return kits


def validar_blog_json(raiz: Path) -> None:
    p = raiz / "data" / "blog.json"
    if not p.exists():
        avi("no existe data/blog.json (¿aún no generado?)")
        return
    try:
        data = json.loads(leer(p))
    except json.JSONDecodeError as e:
        err(f"data/blog.json no parsea: {e}")
        return
    for e in data.get("entradas", []):
        slug = e.get("slug", "?")
        if not isinstance(e.get("cuerpo"), str) or not e.get("cuerpo").strip():
            err(f"blog '{slug}': sin 'cuerpo' → la ficha saldría con 'undefined'")
        if not e.get("titulo"):
            err(f"blog '{slug}': sin título")
        if not e.get("fecha"):
            avi(f"blog '{slug}': sin 'fecha' (generar-seo.py puede fallar)")


# ─────────────────── 2. Cruce dirs ↔ kits.json ↔ sitemap ───────────────────

def validar_cruce(raiz: Path, kits: list[dict]) -> None:
    slugs = {k["slug"] for k in kits if k.get("slug")}
    dirs = {d.name for d in (raiz / "kit").iterdir() if d.is_dir()} if (raiz / "kit").is_dir() else set()

    for d in sorted(dirs - slugs):
        err(f"kit/{d}/: directorio sin entrada en kits.json (página invisible)")
    for s in sorted(slugs - dirs):
        err(f"kit '{s}': en kits.json pero sin directorio kit/{s}/ (enlace = 404)")

    for s in sorted(slugs):
        if s.startswith("kit-kit-"):
            avi(f"slug con prefijo duplicado: '{s}' (revisar generación de slug)")

    sm = raiz / "sitemap.xml"
    if sm.exists():
        urls = re.findall(r"<loc>([^<]+)</loc>", leer(sm))
        # Multi-mercado: /kit/<slug>/ y /de/kit/<slug>/ cuentan igual.
        en_sm = {x for x in re.findall(r"/kit/([^/]+)/?", " ".join(urls)) if x}
        for s in sorted(slugs - en_sm):
            err(f"kit '{s}': falta en sitemap.xml")
        for s in sorted(en_sm - slugs):
            err(f"sitemap.xml: ruta /kit/{s}/ que no corresponde a ningún kit")
        # Toda URL del sitemap debe tener su HTML horneado. Si el overlay trae la
        # traducción pero el prerender no generó la carpeta, el sitemap anuncia
        # un 404 y el job auditar-vivo se pone en rojo en cada push.
        for u in urls:
            ruta = u[len(BASE):].lstrip("/") if u.startswith(BASE) else u
            if ruta == "" or ruta.endswith("/"):
                ruta += "index.html"
            if not (raiz / ruta).exists():
                err(f"sitemap.xml: URL sin HTML horneado: {u}")
    else:
        avi("no existe sitemap.xml")


# ──────────────── 4. La ficha generada es una ficha de verdad ────────────────

def validar_ficha_generada(raiz: Path, slug: str, kit: dict) -> None:
    p = raiz / "kit" / slug / "index.html"
    if not p.exists():
        err(f"kit/{slug}/index.html no existe")
        return
    h = leer(p)

    def falta(cond: bool, msg: str) -> None:
        if not cond:
            err(f"kit/{slug}: {msg}")

    falta('class="ficha"' in h, "sin <section class=\"ficha\"> (no es una ficha)")
    falta("ficha-cab" in h, "sin .ficha-cab (cabecera de ficha)")
    falta('class="volver"' in h, "sin enlace «← Volver»")
    n_sec = h.count('class="seccion-kit"')
    falta(n_sec >= 1, "sin ninguna .seccion-kit (página vacía)")

    tiene_items = any((s.get("items") or []) for s in (kit.get("secciones") or []))
    if tiene_items:
        falta("barra-progreso" in h, "sin .barra-progreso")
        falta("btn-amazon" in h or "amazon.es" in h,
              "sin ningún enlace de compra Amazon (media página)")
        falta("armarCesta" in h, "sin botón de cesta (armarCesta)")

    for marca, desc in MARCADORES_HOME:
        if marca in h:
            err(f"kit/{slug}: contiene '{marca}' ({desc}) → parece la HOME "
                f"copiada dentro del kit")

    # Contador de imprescindibles: debe cuadrar con kits.json (si no, sale
    # «N productos · 0 imprescindibles» y el botón de esenciales desaparece).
    n_es_real = sum(1 for s in (kit.get("secciones") or [])
                    for it in (s.get("items") or [])
                    if it.get("prioridad") == "esencial")
    m_cnt = re.search(r"productos\s*·\s*(\d+)\s*imprescindibles", h)
    if m_cnt and int(m_cnt.group(1)) != n_es_real:
        err(f"kit/{slug}: la ficha dice '{m_cnt.group(1)} imprescindibles' pero "
            f"kits.json tiene {n_es_real} con prioridad=esencial")

    # Botón de cesta coherente: «Llévate todo el kit» sólo si la mayoría de los
    # productos tienen ficha /dp/ que añadir al carrito. Con poca cobertura el
    # botón llevaría a una cesta casi vacía (botón muerto/engañoso).
    items_k = [it for s in (kit.get("secciones") or []) for it in (s.get("items") or [])]
    n_dp = sum(1 for it in items_k
               if re.search(r"/dp/[A-Z0-9]{10}", it.get("afiliado") or ""))
    cov = (n_dp / len(items_k)) if items_k else 0
    if cov < 0.4 and "Llévate todo el kit" in h:
        err(f"kit/{slug}: botón «Llévate todo el kit» con solo {cov:.0%} de fichas "
            f"/dp/ (no añadiría el kit: debería ser la búsqueda de Amazon)")
    if cov >= 0.4 and "Ver todo el kit en Amazon" in h:
        err(f"kit/{slug}: botón de búsqueda con {cov:.0%} de fichas /dp/ "
            f"(podría montar la cesta de verdad)")

    # La ficha debe conservar la estructura envolvente.
    for mini in ("site-header", "site-footer", 'id="app"'):
        falta(mini in h, f"falta '{mini}' (estructura rota)")

    # Los ASIN que la web enseña son los de kits.json: si la ficha es de un
    # horneado anterior, producción sirve el enlace viejo con el dato nuevo
    # (así convivieron la terminal Starlink y su soporte). Es señal de que
    # falta `prerender.py`, no de que el dato esté mal.
    asins_json = {m.group(1) for it in items_k
                  for m in [re.search(r"/dp/([A-Z0-9]{10})", it.get("afiliado") or "")] if m}
    asins_html = set(re.findall(r'data-asin="([A-Z0-9]{10})"', h))
    if asins_json and asins_html and asins_json != asins_html:
        faltan = sorted(asins_json - asins_html)
        sobran = sorted(asins_html - asins_json)
        detalle = []
        if faltan:
            detalle.append(f"faltan en la ficha {', '.join(faltan[:4])}")
        if sobran:
            detalle.append(f"sobran (horneado viejo) {', '.join(sobran[:4])}")
        err(f"kit/{slug}: los ASIN de la ficha no coinciden con kits.json — "
            f"{' · '.join(detalle)} → vuelve a hornear (scripts/prerender.py)")



# ──────────────── 5-6. Estructura común y versión CSS/JS ────────────────

def validar_estructura(raiz: Path) -> None:
    for p in htmls_publicadas(raiz):
        h = leer(p)
        rel = p.relative_to(raiz).as_posix()
        for marcador, nombre in (("site-header", "cabecera"), ("site-footer", "pie"),
                                 ('id="app"', "contenedor #app")):
            if marcador not in h:
                err(f"{rel}: sin {nombre} ('{marcador}')")
        # Cabecera móvil: el botón «Menú» y la nav con id son el contrato del que
        # depende el CSS responsive. Sin ellos, en móvil el menú se corta.
        if "site-header" in h:
            for marcador, nombre in (('class="nav-toggle"', "botón Menú (.nav-toggle)"),
                                     ('id="menu-principal"', "nav#menu-principal")):
                if marcador not in h:
                    avi(f"{rel}: cabecera sin {nombre} (móvil sin menú plegable)")
        if 'class="ubar"' not in h:
            avi(f"{rel}: sin barra superior (.ubar)")


def validar_css_cabecera(raiz: Path) -> None:
    """La nav no puede depender de scroll horizontal: parte las etiquetas.

    Regresión real (2026-11-10): `overflow-x:auto` en `nav` a ≤640 px recortaba
    «El plan» y «Tu zona» a media palabra. El ancho de la nav debe resolverse
    plegando (menú) o envolviendo (wrap), nunca recortando.
    """
    css = raiz / "css" / "styles.css"
    if not css.exists():
        return
    t = css.read_text(encoding="utf-8")
    for m in re.finditer(r"^[ \t]*@media\s*\([^)]*max-width[^{]*\{(.*?)^\}", t,
                         re.S | re.M):
        bloque = m.group(1)
        if re.search(r"(^|[;{\s])nav\s*\{[^}]*overflow-x\s*:\s*(auto|scroll)", bloque, re.S):
            err("css/styles.css: `nav` con overflow-x dentro de un media móvil "
                "(recorta los rótulos del menú)")


def validar_versiones(raiz: Path) -> None:
    css_v: dict[str, list[str]] = {}
    ui_v: dict[str, list[str]] = {}
    rotas: list[str] = []
    malformadas: list[str] = []
    for p in htmls_publicadas(raiz):
        h = leer(p)
        rel = p.relative_to(raiz).as_posix()
        m = re.search(r"styles\.css\?v=([0-9a-zA-Z]+)", h)
        if m:
            css_v.setdefault(m.group(1), []).append(rel)
        else:
            avi(f"{rel}: sin styles.css?v=")
        m = re.search(r"ui\.js\?v=([0-9a-zA-Z]+)", h)
        if m:
            ui_v.setdefault(m.group(1), []).append(rel)
            # Etiqueta rota: ui.js?v=XXX sin cierre ">
            if not re.search(r'ui\.js\?v=[0-9a-zA-Z]+"\s*>', h):
                rotas.append(rel)

        # ATRIBUTOS ROTOS: un href/src cuyo valor se «come» el salto de línea.
        # (El 2026-10-02 un regex de bump de versión se comió el '">' del <link>
        #  de styles.css en 67 ficheros y dejó TODA la web sin CSS.)
        for mm in re.finditer(r'(?:href|src)="[^"\n]*\n', h):
            malformadas.append(f"{rel}: {mm.group().strip()[:80]}")
        # El propio <link> del CSS debe cerrar bien.
        for lm in re.finditer(r'<link[^>]*styles\.css[^>]*>', h):
            if not lm.group().endswith('">'):
                malformadas.append(f"{rel}: <link styles.css> sin cerrar: {lm.group()[:80]}")

    if len(css_v) > 1:
        err(f"styles.css?v= inconsistente: { {k: len(v) for k, v in css_v.items()} }")
    if len(ui_v) > 1:
        err(f"ui.js?v= inconsistente: { {k: len(v) for k, v in ui_v.items()} }")
    if rotas:
        err(f"etiqueta <script ui.js> rota (sin '\"></script>') en: {rotas[:5]}")
    if malformadas:
        err(f"HTML MAL FORMADO (atributo sin cerrar) en {len(malformadas)} sitio(s): "
            f"{malformadas[:5]} — la web saldría SIN CSS")


# ──────────────── 7. JSON-LD ────────────────

def validar_jsonld(raiz: Path, kits: list[dict]) -> None:
    slugs = {k["slug"] for k in kits}
    rx = re.compile(r'<script type="application/ld\+json">\s*(\{.*?\})\s*</script>', re.S)
    for p in htmls_publicadas(raiz):
        h = leer(p)
        rel = p.relative_to(raiz).as_posix()
        for i, m in enumerate(rx.finditer(h), 1):
            raw = m.group(1)
            if "{{" in raw or "}}" in raw:
                err(f"{rel}: JSON-LD #{i} con dobles llaves {{{{" )
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError as e:
                err(f"{rel}: JSON-LD #{i} no parsea ({e})")
                continue
            if obj.get("@type") == "ItemList":
                for it in obj.get("itemListElement", []):
                    u = it.get("url", "")
                    if "/kit/" in u:
                        s = u.rstrip("/").split("/")[-1]
                        if s not in slugs:
                            err(f"{rel}: ItemList referencia /kit/{s}/ inexistente")
            if rel.startswith("blog/") and "author" in obj:
                a = obj.get("author")
                nombre = a.get("name", "") if isinstance(a, dict) else str(a)
                # Organization "Kit72h" es la marca: correcto. Solo molesta si
                # aparece un nombre de persona.
                if (isinstance(a, dict) and a.get("@type") == "Person") or \
                   (nombre and "kit72h" not in nombre.lower()):
                    avi(f"{rel}: JSON-LD con 'author' = {nombre!r} (no debe haber nombres)")


# ──────────────── 8. Enlaces internos de la home ────────────────

def validar_enlaces_home(raiz: Path, kits: list[dict]) -> None:
    slugs = {k["slug"] for k in kits}
    fuentes = [raiz / "index.html", raiz / "js" / "ui.js"]
    rx = re.compile(r'href="(/kit/[^"#?]+)"')
    for p in fuentes:
        if not p.exists():
            continue
        h = leer(p)
        for href in sorted(set(rx.findall(h))):
            if "${" in href:
                continue  # template literal (p. ej. `/kit/${k.slug}/`), no es un enlace real
            s = href.rstrip("/").split("/")[-1]
            if s and s not in slugs:
                err(f"{p.name}: enlace interno {href} → no existe ese kit")


# ──────────────── 10. Guardia de privacidad ────────────────

def validar_privacidad(raiz: Path) -> None:
    rx = re.compile("|".join(VETADOS), re.I)
    for p in htmls_publicadas(raiz):
        h = leer(p)
        m = rx.search(h)
        if m:
            err(f"{p.relative_to(raiz).as_posix()}: término vetado '{m.group()}'")
        # Compliance Amazon Afiliados: toda página con enlaces Amazon exige disclosure visible.
        # Vale cualquier dominio (.es, .de, .fr, .it, .nl, .co.uk, .com).
        if re.search(r"amazon\.(es|de|fr|it|nl|co\.uk|com)", h) and "tag=" in h                 and 'id="disclosure"' not in h:
            err(f"{p.relative_to(raiz).as_posix()}: enlaces Amazon sin disclosure "
                f"(política Afiliados — añadir <p id=\"disclosure\">)</p>")


# ─────────────── 11. Mercados: hreflang, idioma y dominio correctos ───────────────

# ──────── 10 bis. Tracking IDs: uno por sección (portada / fichas / blog) ────────

def _mercado_de(ruta_rel: str, mercados: list) -> dict | None:
    primero = ruta_rel.split("/")[0] if "/" in ruta_rel else ruta_rel
    for m in mercados:
        if m["ruta"] == "/":
            continue
        if m["ruta"].strip("/") == primero:
            return m
    return next((m for m in mercados if m["ruta"] == "/"), None)


def validar_tags_por_seccion(raiz: Path) -> None:
    """Amazon solo informa por tracking ID. Si la portada, las fichas y el blog no
    llevan IDs distintos, los informes no dicen qué convierte. Y un tag de otro
    mercado contamina o pierde la comisión."""
    try:
        d = json.loads((raiz / "data" / "mercados.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        err("no se puede leer data/mercados.json para validar tags")
        return
    mercados = [m for m in d.get("mercados", []) if m.get("activo", True)]
    permitidos = {t for m in mercados
                  for t in ((m.get("amazon") or {}).get("tags") or {}).values() if t}
    usados = {}

    def revisar(carpeta: Path, seccion: str, etiqueta: str) -> None:
        if not carpeta.exists():
            return
        for html in sorted(carpeta.rglob("index.html")):
            rel = html.relative_to(raiz).as_posix()
            m = _mercado_de(rel, mercados)
            if not m:
                continue
            esperado = ((m.get("amazon") or {}).get("tags") or {}).get(seccion) or ""
            h = leer(html)
            if "amazon." not in h:
                continue
            if esperado:
                if esperado not in h:
                    err(f"{rel}: {etiqueta} sin su tag de sección ({esperado}) — "
                        f"los informes de afiliado irían a ciegas")
                usados[seccion] = usados.get(seccion, set()) | {esperado}
            for t in set(re.findall(r"[?&]tag=([\w-]+)", h)):
                if t not in permitidos:
                    err(f"{rel}: tag '{t}' no declarado en data/mercados.json")

    revisar(raiz / "kit", "kits", "ficha")
    revisar(raiz / "blog", "blog", "guía")
    for m in mercados:
        home = (raiz / m["ruta"].strip("/") / "index.html") if m["ruta"] != "/" else (raiz / "index.html")
        if not home.exists():
            continue
        esperado = ((m.get("amazon") or {}).get("tags") or {}).get("home") or ""
        h = leer(home)
        if esperado and "amazon." in h and esperado not in h:
            err(f"{home.relative_to(raiz).as_posix()}: portada sin su tag ({esperado})")

    if usados:
        avi("tags por sección en uso: " +
            " · ".join(f"{k}={','.join(sorted(v))}" for k, v in sorted(usados.items())))


def validar_mercados(raiz: Path) -> None:
    """Cada mercado tiene que estar de verdad traducido y bien enlazado:
    portada presente, <html lang> propio, hreflang, canonical con su prefijo y
    enlaces al Amazon de SU país. Ese último es el que caza un mercado horneado
    con la plantilla de otro."""
    try:
        d = json.loads((raiz / "data" / "mercados.json").read_text(encoding="utf-8"))
        mercados = [m for m in d.get("mercados", []) if m.get("activo", True)]
    except (OSError, json.JSONDecodeError):
        err("no se puede leer data/mercados.json")
        return

    for m in mercados:
        if m["ruta"] == "/":
            continue
        pre = m["ruta"].strip("/")
        home = raiz / pre / "index.html"
        if not home.exists():
            err(f"mercado '{m['id']}': falta {pre}/index.html (el país no existe)")
            continue
        h = leer(home)
        if f'lang="{m["lang"]}"' not in h:
            err(f"{pre}/: <html lang> no es '{m['lang']}'")
        if f'data-mercado="{m["id"]}"' not in h:
            err(f"{pre}/: sin data-mercado=\"{m['id']}\" (el JS no sabría el país)")
        n_alt = h.count('rel="alternate" hreflang=')
        if n_alt < 3:
            err(f"{pre}/: solo {n_alt} hreflang (mínimo 3 entre mercados + x-default)")
        if f'<link rel="canonical" href="{BASE}{m["ruta"]}">' not in h:
            err(f"{pre}/: canonical que no apunta a {BASE}{m['ruta']}")
        dom_corto = m["amazon"]["dominio"].replace("www.", "")
        for otro in set(re.findall(r"amazon\.(?:es|de|fr|it|nl|co\.uk|com)", h)):
            if otro != dom_corto:
                err(f"{pre}/: enlaza a {otro} y su mercado es {dom_corto}")
                break

    idx = (raiz / "index.html").read_text(encoding="utf-8", errors="ignore")
    if 'hreflang="x-default"' not in idx:
        err("index.html: sin hreflang x-default (Google no sabe cuál es la versión base)")

    pendientes = [m["id"] for m in mercados
                  if m.get("amazon", {}).get("tagPendiente")]
    if pendientes:
        avi(f"mercados sin tag de afiliado propio (enlaces abren la tienda pero no "
            f"comisionan): {', '.join(pendientes)}")


# ──────── 12. Auditoría de enlaces: el ASIN es el producto anunciado ────────

def validar_auditoria_enlaces(raiz: Path, kits: list[dict]) -> None:
    """Un enlace con `tag=` y HTTP 200 puede llevar al producto equivocado: pasó
    el 2026-11-17 con el soporte XXSSTUDIO en la tarjeta de la terminal Starlink
    y con un Messenger en la del inReach Mini 3. Ese fallo no se ve sin abrir
    Amazon, así que el gate consume la auditoría hecha por
    scripts/auditar-enlaces.py y bloquea si algún ASIN sigue en mismatch."""
    ruta = raiz / "data" / "auditoria-enlaces.json"
    if not ruta.exists():
        avi("sin data/auditoria-enlaces.json: nadie ha comprobado que cada ASIN "
            "sea el producto anunciado (python scripts/auditar-enlaces.py)")
        return
    try:
        doc = json.loads(ruta.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        err("data/auditoria-enlaces.json ilegible")
        return

    auditados = {i["asin"]: i for i in doc.get("items", [])}
    generado = doc.get("generado", "")
    if generado:
        try:
            dias = (datetime.now(timezone.utc) - datetime.strptime(
                generado, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).days
            if dias > 30:
                avi(f"auditoría de enlaces de hace {dias} días: los ASIN cambian "
                    f"(python scripts/auditar-enlaces.py)")
        except ValueError:
            pass

    for kit in kits:
        for sec in kit.get("secciones", []):
            for it in sec.get("items", []):
                m = re.search(r"/dp/([A-Z0-9]{10})", it.get("afiliado") or "")
                if not m:
                    continue
                a = auditados.get(m.group(1))
                if not a:
                    avi(f"{kit['slug']}: {m.group(1)} sin auditar — vuelve a lanzar "
                        f"scripts/auditar-enlaces.py")
                    continue
                if a.get("estado") in ("mismatch", "duplicado", "sin_datos"):
                    err(f"{kit['slug']}: «{it.get('producto')}» enlaza {a['asin']}, que en "
                        f"Amazon es «{(a.get('titulo_amazon') or 'SIN DATOS')[:70]}» — "
                        f"{a.get('motivo')}")


# ──────── 13. Cielo despejado: no prometas satélite donde no hay cielo ────────

# El SOS del inReach exige vista despejada del cielo (manual de Garmin: «Ensure
# you have a clear view of the sky»). Prometer cobertura satelital «sin visión
# de cielo» es una promesa de seguridad falsa en una web de emergencias.
PROMESA_SAT = re.compile(
    r"(sin\s+cobertura|donde\s+no\s+hay\s+cobertura|sin\s+red|cualquier\s+lugar|"
    r"cualquier\s+punto|unica\s+forma|única\s+forma)", re.I)
SIN_CIELO = re.compile(r"(sin\s+(visi[oó]n|visibilidad)|no\s+hay\s+(visi[oó]n|visibilidad))"
                       r"[^.]{0,40}cielo", re.I)
SATELITE = re.compile(r"(messenger|inreach|sat[eé]lit|\bsos\b)", re.I)
# En el blog solo se persigue el SOS: hablar de «internet satelital sin cobertura»
# es correcto para Starlink y daría falso positivo en cada artículo.
SATELITE_SOS = re.compile(r"(messenger|inreach|\bsos\b|mensajer[ií]a\s+satelital)", re.I)


def _frases(t: str) -> list[str]:
    return [f.strip() for f in re.split(r"(?<=[.;:!?])\s+|\n+", t or "") if f.strip()]


def _potencias(texto: str) -> list[float]:
    """Cifras en vatios de un texto, incluidas las de rango («0,5-2 W»)."""
    vals: list[float] = []
    for m in re.finditer(r"(\d+(?:[.,]\d+)?)(?:\s*-\s*(\d+(?:[.,]\d+)?))?\s*"
                         r"(?:w\b|vatios|watios)", texto, re.I):
        for g in (m.group(1), m.group(2)):
            if g:
                vals.append(float(g.replace(",", ".")))
    return vals


def _reglas_seguridad(frase: str, contexto: str | None = None) -> list[str]:
    """Claims de seguridad con cifra: se comprueban contra la fuente oficial.

    Cada regla nació de un error real publicado. `contexto` es la frase con la
    anterior, porque el tema (PMR446, generador) puede venir de antes.
    """
    ctx = contexto or frase
    fallos: list[str] = []

    # PMR446 sin licencia = 0,5 W (500 mW). «Hasta 2 W» es una emisora que
    # exige licencia de radioaficionado.
    # La frase que habla de radioafición CON licencia (HF/VHF/UHF, 10-100 W) no
    # es un claim PMR446: el contexto la menciona, pero el sujeto es otro
    # servicio. Ya se equivocó una vez acusando un artículo correcto.
    if (re.search(r"\bpmr\s?446\b|446\s?mhz|walkie", ctx, re.I)
            and not re.search(r"radioafici|radio\s?amateur", frase, re.I)):
        for v in _potencias(frase):
            if v > 0.5:
                fallos.append(f"PMR446 con {v:g} W: el máximo legal sin licencia "
                              f"es 0,5 W, no 2 W")
                break

    # Generador: nunca dentro y a más de 6 m (CDC, 20 pies) de huecos.
    if re.search(r"generador|grupo\s+electr[oó]geno", ctx, re.I):
        for m in re.finditer(r"(\d+(?:[.,]\d+)?)\s*\+?\s*(?:m\b|metros)", frase, re.I):
            if float(m.group(1).replace(",", ".")) < 6:
                fallos.append(f"generador a «{m.group(0).strip()}»: el CDC pide más "
                              f"de 6 m (20 pies) de ventanas, puertas y respiraderos")
                break

    # Bebé: habitación 16-20 °C y gorro fuera al entrar en casa (NHS).
    if (re.search(r"beb[eé]|ni[nñ]o", frase, re.I)
            and re.search(r"gorro|gorra", frase, re.I)
            and re.search(r"duerme|dormir|dormir[aá]", frase, re.I)
            and not re.search(r"no\s+para\s+dormir|sin\s+gorro|gorro\s+fuera|"
                              r"quita[r]?\s+el\s+gorro", frase, re.I)):
        fallos.append("bebé durmiendo con gorro dentro de casa: el NHS pide 16-20 °C "
                      "y quitar el gorro al entrar")

    return fallos


def validar_claims_satelite(raiz: Path) -> None:
    def textos(nodo, ruta: str):
        if isinstance(nodo, dict):
            for k, v in nodo.items():
                yield from textos(v, f"{ruta}.{k}")
        elif isinstance(nodo, list):
            for i, v in enumerate(nodo):
                yield from textos(v, f"{ruta}[{i}]")
        elif isinstance(nodo, str):
            yield nodo, ruta

    fuentes = [
        ("data/kits.json", SATELITE),        # catálogo: cualquier promesa satelital
        ("data/blog.json", SATELITE_SOS),    # blog: solo el SOS del messenger
    ]
    for fichero, patron in fuentes:
        ruta = raiz / fichero
        if not ruta.exists():
            continue
        for texto, donde in textos(json.loads(ruta.read_text(encoding="utf-8")), fichero):
            frases = _frases(texto)
            for i, frase in enumerate(frases):
                for fallo in _reglas_seguridad(frase, " ".join(frases[max(0, i - 1):i + 2])):
                    err(f"{donde}: {fallo} — «{frase[:110]}»")
                if not patron.search(frase):
                    continue
                # el matiz de cielo puede ir en la frase siguiente del mismo campo
                ventana = " ".join(frases[i:i + 2])
                if SIN_CIELO.search(frase) and not re.search(r"pero|aun\s+as[ií]|aunque", frase, re.I):
                    err(f"{donde}: promete satélite «sin visión de cielo» — el SOS del "
                        f"inReach exige cielo despejado: «{frase[:110]}»")
                elif PROMESA_SAT.search(frase) and not re.search(r"cielo|despejad", ventana, re.I):
                    err(f"{donde}: cobertura satelital sin la condición de cielo despejado: "
                        f"«{frase[:110]}»")
                for fallo in _reglas_seguridad(frase, " ".join(frases[max(0, i - 1):i + 2])):
                    err(f"{donde}: {fallo} — «{frase[:110]}»")


# ──────── 14. Overlays de idioma completos (no se pierden al traducir) ────────

def validar_overlays_idioma(raiz: Path, kits: list[dict]) -> None:
    """`traducir.py kits` reescribía el overlay entero y borraba `blog`: el
    mercado dejaba de hornear 73 posts y el gasto de traducción se perdía en
    silencio. Aquí se vigila que cada idioma conserve sus dos bloques y que el
    número de items por kit cuadre con kits.json (si no, la ficha se descuadra)."""
    carpeta = raiz / "data" / "i18n" / "contenido"
    if not carpeta.is_dir():
        return
    slugs = {k["slug"]: k for k in kits}
    for f in sorted(carpeta.glob("*.json")):
        lang = f.stem
        try:
            ov = json.loads(leer(f))
        except json.JSONDecodeError:
            err(f"overlay {lang}.json no parsea")
            continue
        if "kits" not in ov:
            err(f"overlay {lang}.json sin bloque 'kits' (traducción perdida)")
        else:
            for slug, k in slugs.items():
                t = ov["kits"].get(slug)
                if not t:
                    avi(f"overlay {lang}: falta el kit {slug}")
                    continue
                n_es = sum(len(s.get("items") or []) for s in k.get("secciones") or [])
                n_tr = sum(len(s.get("items") or []) for s in t.get("secciones") or [])
                if n_es != n_tr:
                    err(f"overlay {lang}: {slug} tiene {n_tr} items traducidos y "
                        f"kits.json {n_es} → ficha descuadrada, vuelve a traducir")
        if "blog" not in ov:
            err(f"overlay {lang}.json sin bloque 'blog' — se han perdido los posts "
                f"traducidos (¿traducir.py kits suelto?)")


# ─────────────────────────────── main ───────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description="Gate de calidad de kit72h")
    ap.add_argument("--solo-kit", help="valida solo un kit por slug")
    ap.add_argument("--aviso-error", action="store_true",
                    help="trata los AVISOs como ERROR (modo estricto)")
    args = ap.parse_args()

    kits = validar_kits_json(RAIZ)
    validar_blog_json(RAIZ)

    if args.solo_kit:
        kits = [k for k in kits if k.get("slug") == args.solo_kit]
        if not kits:
            err(f"--solo-kit {args.solo_kit}: no existe en kits.json")
    else:
        validar_cruce(RAIZ, kits)
        validar_estructura(RAIZ)
        validar_css_cabecera(RAIZ)
        validar_versiones(RAIZ)
        validar_jsonld(RAIZ, kits)
        validar_enlaces_home(RAIZ, kits)
        validar_privacidad(RAIZ)
        validar_mercados(RAIZ)
        validar_tags_por_seccion(RAIZ)

    validar_auditoria_enlaces(RAIZ, kits)
    validar_claims_satelite(RAIZ)
    validar_overlays_idioma(RAIZ, kits)

    for k in kits:
        validar_ficha_generada(RAIZ, k["slug"], k)

    print("═" * 62)
    print("  GATE DE CALIDAD — kit72h")
    print("═" * 62)

    if avisos:
        print(f"\n⚠  AVISOS ({len(avisos)}):")
        for a in avisos:
            print(f"   · {a}")

    if errores:
        print(f"\n❌ ERRORES ({len(errores)}) — NO PUSHEAR:")
        for e in errores:
            print(f"   ✗ {e}")
    else:
        print("\n✅ 0 errores.")

    if args.aviso_error and avisos:
        print("\n(modo estricto: AVISOs cuentan como ERROR)")
        return 1
    return 1 if errores else 0


if __name__ == "__main__":
    sys.exit(main())
