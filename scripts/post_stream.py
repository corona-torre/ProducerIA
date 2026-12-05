"""After a stream/recording ends: transcribe the new recording(s) on GPU, write the objective
report, and let Chayo's memory learn from it. Launched hidden by the bridge; all output goes
to data/post_stream.log. Stops by itself if Morris goes live again (resumes next time).

  .venv\\Scripts\\python.exe scripts\\post_stream.py
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CONTROLLER = "http://127.0.0.1:8765"
LOCK = DATA / "post_stream.lock"
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW: nothing may appear on the captured screen


def log(msg: str):
    with open(DATA / "post_stream.log", "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")


def get(path: str, timeout: float = 10):
    with urllib.request.urlopen(CONTROLLER + path, timeout=timeout) as r:
        return json.load(r)


def record_dir() -> str:
    f = DATA / "record_dir.txt"
    return f.read_text(encoding="utf-8").strip() if f.exists() else ""


def main():
    if LOCK.exists() and time.time() - LOCK.stat().st_mtime < 6 * 3600:
        log("ya hay uno corriendo"); return
    LOCK.write_text(str(time.time()))
    try:
        rec = record_dir()
        if not rec or not Path(rec).exists():
            log("sin carpeta de grabaciones"); return
        before = {f.name for f in (DATA / "transcripciones").glob("*.jsonl")}
        cmd = ["docker", "run", "--rm", "--gpus", "all", "-e", "TZ=America/Mexico_City",
               "-e", "PYTHONUNBUFFERED=1", "-e", "RECENT_DAYS=3",
               "-v", f"{rec}:/rec:ro", "-v", "V:/AI/models:/models",
               "-v", f"{DATA}:/data", "-v", f"{ROOT / 'scripts'}:/scripts",
               "produceria-stt", "python", "/scripts/transcribir_grabaciones.py"]
        log("transcribiendo…")
        with open(DATA / "post_stream.log", "a", encoding="utf-8") as out:
            code = subprocess.call(cmd, stdout=out, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        if code == 3:
            log("al aire: se retoma al terminar el siguiente stream"); return
        new = sorted(f.stem for f in (DATA / "transcripciones").glob("*.jsonl")
                     if f.name not in before and f.stat().st_size > 0)
        for stem in new:
            log(f"reporte {stem}")
            subprocess.call([sys.executable, str(ROOT / "scripts" / "reporte_stream.py"), stem],
                            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, creationflags=NO_WINDOW,
                            env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        if new:
            try:
                log(f"memoria: {get('/memoria/aprender', 900)}")
            except Exception as e:
                log(f"memoria falló: {e}")
        log(f"listo ({len(new)} nuevos)")
    except Exception as e:
        log(f"error: {e}")
    finally:
        LOCK.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
