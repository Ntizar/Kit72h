#!/usr/bin/env python3
"""Refresco semanal del snapshot de /zona/ (cron, sin LLM).

Ejecuta zona-snapshot.py (descarga paciente de Overpass con reintentos). Solo si
consigue las 4 capas hace commit + push de data/zona/ a main (GitHub Pages lo
sirve). Si queda incompleto, NO publica nada y se reintenta la semana siguiente.
Pensado para cronjob_manage con no_agent=True; el stdout es el informe.
"""
import subprocess, sys, pathlib, datetime

REPO = pathlib.Path(__file__).resolve().parent.parent
SNAP = REPO / "scripts" / "zona-snapshot.py"
DATA = REPO / "data" / "zona"


def run(*cmd):
    return subprocess.run(cmd, cwd=REPO, capture_output=True, text=True)


def main():
    print(f"[zona-refresco] {datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')}")
    r = run(sys.executable, str(SNAP), str(DATA))
    sys.stderr.write(r.stderr)
    completo = (r.returncode == 0)
    if not completo:
        print(f"[zona-refresco] snapshot INCOMPLETO (rc={r.returncode}); no se publica. Se reintenta la próxima semana.")
        return
    # ¿cambió algo?
    run("git", "add", "data/zona")
    diff = run("git", "diff", "--cached", "--quiet", "--", "data/zona")
    if diff.returncode == 0:
        print("[zona-refresco] snapshot completo y sin cambios; nada que publicar.")
        return
    msg = "datos(zona): snapshot semanal de recursos de emergencia (OSM/Overpass)"
    c = run("git", "commit", "-m", msg, "--", "data/zona")
    if c.returncode != 0:
        print("[zona-refresco] commit falló:\n" + c.stdout + c.stderr); return
    p = run("git", "push", "origin", "HEAD")
    if p.returncode != 0:
        print("[zona-refresco] push falló:\n" + p.stdout + p.stderr); return
    print("[zona-refresco] snapshot completo publicado en main (Pages lo servirá).")


if __name__ == "__main__":
    main()
