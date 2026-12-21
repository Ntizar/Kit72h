#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Kit72h — horneado con Playwright (alternativa al CLI de Chrome).

Motivo: en el VM de NaN el CLI de Chrome (`--dump-dom`) se CUELGA sin devolver
nada, incluso en una página trivial → `scripts/prerender.py` acumula un FALLO de
90 s por página y deja chromes huérfanos. Playwright, en cambio, hornea la home
en ~8 s.

Reutiliza `scripts/prerender.py` ENTERO (rutas, inyección de metadatos, JSON-LD,
marcadores) y solo cambia cómo obtiene el DOM: Playwright navega y devuelve
`page.content()`. Todas las rutas son relativas al propio script, así que
funciona igual en el repo canónico y en una copia.

Uso (requiere playwright; en el VM vive en ~/.mastermind/venv):
    ~/.mastermind/venv/bin/python scripts/prerender_playwright.py
"""
import os
import sys
from pathlib import Path

# libs de Chrome (libatk, etc.) que no están en el sistema: sin esto el
# chromium de Playwright arranca con exitCode=127 (libatk-1.0.so.0 missing).
_libs = f"{Path.home()}/.chrome-libs"
# libatomic.so.1 para el DRIVER node de Playwright (sin el: «Connection closed
# while reading from the driver»). Lo extrae ~/.mastermind/lib; lo necesita
# cualquier invocacion directa, no solo la que viene del re-exec de prerender.py.
_mm = f"{Path.home()}/.mastermind/lib"
_extra = f"{_mm}:{_libs}/usr/lib/x86_64-linux-gnu:{_libs}/lib/x86_64-linux-gnu"
_actual = os.environ.get("LD_LIBRARY_PATH", "")
if _extra not in _actual:
    os.environ["LD_LIBRARY_PATH"] = f"{_extra}:{_actual}" if _actual else _extra

# PLAYWRIGHT_BROWSERS_PATH heredado de Hermes apunta a /opt/hermes/tools (sin
# navegadores): si no hay chromium ahí, fuera para que use ~/.cache/ms-playwright.
import glob as _glob
_pb = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
if _pb and not _glob.glob(os.path.join(_pb, "chromium*")):
    os.environ.pop("PLAYWRIGHT_BROWSERS_PATH", None)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import prerender as P  # noqa: E402

try:
    from playwright.sync_api import sync_playwright  # noqa: E402
except ImportError:
    sys.stderr.write("FALTA playwright: instala con 'uv pip install playwright && playwright install chromium'\n")
    raise SystemExit(3)

_ctx = {"pw": None, "browser": None, "page": None}
_vueltas = 0
CADA_PAGINA = 8   # rutas por página antes de cambiarla (el renderer acumula memoria)


def _nueva_pagina():
    """Página limpia: con una sola página para 692 rutas el renderer crecía hasta
    que chromium se caía («Target page, context or browser has been closed») y el
    horneado moría a la ruta 17 de 154, tirando el run entero."""
    if _ctx["page"] is not None:
        try:
            _ctx["page"].close()
        except Exception:
            pass
    _ctx["page"] = _ctx["browser"].new_page(viewport={"width": 1366, "height": 900})


def _reiniciar():
    """Navegador nuevo tras una caída del proceso (memoria, crash del renderer)."""
    try:
        if _ctx["browser"] is not None:
            _ctx["browser"].close()
    except Exception:
        pass
    _ctx["browser"] = _launch(_ctx["pw"])
    _nueva_pagina()


def _chromium_instalado():
    """Build de Chromium realmente presente en ~/.cache/ms-playwright.

    Playwright exige EXACTAMENTE el build de su propia versión (p. ej. 1243) y en
    el VM a veces solo hay otro (1248): sin esto el horneado entero muere con
    «Executable doesn't exist» y no se publica nada (incidente 2026-10-17).
    Preferimos el headless shell (lo que Playwright lanza) y si no, el chromium
    completo. Si no hay NINGUNO instalado devolvemos None → lanza él solo y el
    error sigue siendo el de siempre («playwright install»).
    """
    import glob
    casa = Path.home() / ".cache" / "ms-playwright"
    # Chromium completo ANTES que el headless shell: el shell (1255) aborta con SIGTRAP
    # («trap int3») a las ~15 rutas y se lleva por delante el horneado entero (9-dic-2026).
    patrones = ("chromium-*/chrome-linux*/chrome",
                "chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell")
    for p in patrones:
        cands = sorted(glob.glob(str(casa / p)))
        if cands:
            return cands[-1]
    # Último recurso: el headless shell que vive fuera de la caché de Playwright
    # (Chrome for Testing 131). Sobrevive a una limpieza de ~/.cache/ms-playwright,
    # que dejó el chromium-1255 vacío el 14-dic-2026 y mataba el horneado entero.
    local = (Path.home() / ".local" / "share" / "chrome-headless-shell"
             / "chrome-headless-shell-linux64" / "chrome-headless-shell")
    if local.exists():
        return str(local)
    return None


def _launch(pw):
    # --js-flags acota el heap del renderer: sin tope, en 3,9 GB de RAM el proceso
    # crecía hasta abortar (SIGTRAP) a mitad del horneado.
    # --in-process-gpu: en esta VM el proceso GPU muere y Chromium aborta con
    # «GPU process isn't usable. Goodbye.» (SIGABRT) a mitad del horneado. Con el GPU
    # dentro del proceso del navegador no hay proceso aparte que se caiga.
    kw = {"args": ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                   "--in-process-gpu", "--disable-gpu-sandbox",
                   "--js-flags=--max-old-space-size=512"]}
    try:
        esperado = Path(pw.chromium.executable_path)
        falta = not esperado.exists()
    except Exception:
        esperado, falta = None, True
    if falta:
        exe = _chromium_instalado()
        if exe:
            kw["executable_path"] = exe
            print("prerender_playwright: el build de Playwright (%s) no está → uso %s"
                  % (esperado, exe), flush=True)
    return pw.chromium.launch(**kw)


def dump_pw(chrome, url, marca_esperada, timeout=45000):
    """Igual que P.dump pero con Playwright: 3 intentos hasta ver la marca."""
    global _vueltas
    html = ""
    for intento in range(3):
        try:
            if _ctx["page"] is None or _ctx["page"].is_closed():
                _nueva_pagina()
            _ctx["page"].goto(url, wait_until="domcontentloaded", timeout=timeout)
            _ctx["page"].wait_for_timeout(4500)
            html = _ctx["page"].content()
        except Exception as ex:
            print("    retry %d %s: %s" % (intento, url, ex), flush=True)
            # Navegador caído (memoria): otro proceso y se reintenta la misma ruta.
            if "closed" in str(ex).lower() or "crash" in str(ex).lower():
                _reiniciar()
        if marca_esperada in html:
            break
    _vueltas += 1
    if _vueltas % CADA_PAGINA == 0:
        # Reciclar el NAVEGADOR, no solo la página: la memoria del renderer se recupera
        # y, si el proceso se ha caído, el siguiente arranca limpio (~1,5 s cada 8 rutas).
        _reiniciar()
    if "<title>" not in html or 'id="app"' not in html:
        raise AssertionError("dump vacío: %s" % url)
    return html


def main():
    P.encontrar_chrome = lambda: "playwright"   # main() no usará el CLI
    P.dump = dump_pw

    _ctx["pw"] = sync_playwright().start()
    _ctx["browser"] = _launch(_ctx["pw"])
    _ctx["page"] = _ctx["browser"].new_page(viewport={"width": 1366, "height": 900})
    code = 0
    try:
        P.main()
    except SystemExit as e:
        code = int(e.code or 0)
    finally:
        try:
            _ctx["browser"].close()
            _ctx["pw"].stop()
        except Exception:
            pass
    sys.exit(code)


if __name__ == "__main__":
    main()
