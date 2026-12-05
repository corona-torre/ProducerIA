"""Clip log (bitácora) for the external post-production project.

Three kinds of entries, all with positions inside the OBS recording (HH:MM:SS.mmm):
- "marca":    end = right before Morris' command; start left to the post-production
              (suggested lookback window included).
- "duracion": exact start/end = the N seconds before the command.
- "rango":    exact start/end between "empieza clip" … "termina clip".

Each recording session gets data/clips/<start>.jsonl (machine) and .md (human).
Commands are parsed locally so the timestamp does not depend on Gemini.
"""
import json
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger("clips")

CLIP_WORD = r"(clip|cl[ií]p|clips|m[aá]rcalo|m[aá]rcamelo|marca(?:lo)? (?:eso|esto|clip)|eso es clip)"
START = re.compile(r"\b(empieza|empezamos|inicia|arranca|comienza|abre)\w*\b.*\bclip", re.I)
END = re.compile(r"\b(termina|terminamos|cierra|corta|acaba|finaliza)\w*\b.*\bclip", re.I)
ANY = re.compile(CLIP_WORD, re.I)
NUM = {"un": 1, "una": 1, "uno": 1, "medio": 0.5, "dos": 2, "tres": 3, "cinco": 5, "diez": 10,
       "quince": 15, "veinte": 20, "treinta": 30, "cuarenta": 40, "cuarenta y cinco": 45}
DURATION = re.compile(
    r"\bde\s+(\d+|un|una|uno|medio|dos|tres|cinco|diez|quince|veinte|treinta|cuarenta(?: y cinco)?)"
    r"\s*(segundos?|seg|minutos?|min)\b", re.I)


def parse_command(text: str) -> tuple[str, float | None] | None:
    """('rango_inicio'|'rango_fin'|'duracion'|'marca', seconds) or None if not a clip command."""
    if START.search(text):
        return "rango_inicio", None
    if END.search(text):
        return "rango_fin", None
    if not ANY.search(text):
        return None
    if m := DURATION.search(text):
        raw = m.group(1).lower()
        n = float(raw) if raw.isdigit() else NUM.get(raw, 0)
        secs = n * 60 if m.group(2).lower().startswith("min") else n
        if secs > 0:
            return "duracion", secs
    return "marca", None


def tc_to_s(tc: str | None) -> float | None:
    if not tc:
        return None
    h, m, s = tc.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def s_to_tc(s: float) -> str:
    s = max(0.0, s)
    return f"{int(s // 3600):02d}:{int(s % 3600 // 60):02d}:{s % 60:06.3f}"


class ClipLog:
    def __init__(self, data_dir: Path, obs, heard, context_fn, lookback_s: float = 90):
        self.dir = data_dir / "clips"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.obs, self.heard, self.context_fn = obs, heard, context_fn
        self.lookback_s = lookback_s
        self.open_range: dict | None = None
        # Spoken confirmations; main.py swaps in Chayo's phrase bank
        self.line = lambda key, default, **fmt: default.format(**fmt)
        self.count = 0
        self._session: tuple[Path, float] | None = None  # (file base, last position)
        self.host_dir = os.environ.get("HOST_DATA_DIR", "")

    # --- positions ---
    def _record_pos_at(self, wall: float) -> tuple[float | None, float | None]:
        """Recording and stream positions (s) at a past wall-clock time."""
        tc = self.obs.timecodes()
        lag = time.time() - wall
        rec, stream = tc_to_s(tc.get("record")), tc_to_s(tc.get("stream"))
        return (rec - lag if rec is not None else None,
                stream - lag if stream is not None else None)

    def _session_file(self) -> Path:
        """One file per recording (or stream, when only streaming): named after the
        wall-clock time it started. Kept while the position keeps growing (rounding to the
        minute could otherwise split one session in two)."""
        rec, stream = self._record_pos_at(time.time())
        pos = rec if rec is not None else (stream or 0)
        if self._session and pos >= self._session[1]:
            self._session = (self._session[0], pos)
            return self._session[0]
        started = time.time() - pos
        base = self.dir / datetime.fromtimestamp(started).strftime("%Y-%m-%d_%H-%M")
        self._session = (base, pos)
        return base

    def recent(self, limit: int = 30) -> dict:
        """Clips of the latest session (for the escaleta page)."""
        files = sorted(self.dir.glob("*.jsonl"), key=lambda f: f.stat().st_mtime)
        if not files:
            return {"archivo": None, "carpeta": self._host(self.dir), "clips": []}
        last = files[-1]
        clips = [json.loads(l) for l in last.read_text(encoding="utf-8").splitlines() if l.strip()]
        return {"archivo": self._host(last.with_suffix(".md")), "carpeta": self._host(self.dir),
                "clips": clips[-limit:][::-1]}

    def _host(self, path: Path) -> str:
        """Path as Morris sees it in Windows (the container sees /data)."""
        if not self.host_dir:
            return str(path)
        rel = path.relative_to(self.dir.parent)
        return self.host_dir.rstrip("\\/") + "\\" + str(rel).replace("/", "\\")

    def _transcript(self, start_wall: float, end_wall: float) -> str:
        return " ".join(h["text"] for h in self.heard
                        if h["end"] >= start_wall and h["start"] <= end_wall)

    # --- commands ---
    def handle(self, text: str, said_at: float) -> str | None:
        """Process a clip command spoken at `said_at` (utterance start). Returns Chayo's short
        confirmation, or None if the text is not a clip command."""
        cmd = parse_command(text)
        if not cmd:
            return None
        kind, secs = cmd
        end_wall = said_at - 0.3  # the command itself stays out of the clip
        if kind == "rango_inicio":
            self.open_range = {"start_wall": said_at + 0.5, "text": text}
            return self.line("clip_arranco", "Arrancó el clip.")
        if kind == "rango_fin":
            if not self.open_range:
                kind = "marca"  # "termina clip" without a start: treat as a point mark
            else:
                start_wall = self.open_range["start_wall"]
                self.open_range = None
                self._write("rango", start_wall, end_wall, text, exact=True)
                return self.line("clip_cerrado", "Clip cerrado, {seg}.", seg=f"{int(end_wall - start_wall)} segundos")
        if kind == "duracion":
            self._write("duracion", end_wall - secs, end_wall, text, exact=True)
            return self.line("clip_duracion", "Clip de {seg} marcado.", seg=f"{int(secs)} segundos")
        self._write("marca", end_wall - self.lookback_s, end_wall, text, exact=False)
        return self.line("clip_marcado", "Clip marcado.")

    def mark_button(self) -> dict:
        """Stream Deck button: a point mark at this moment."""
        now = time.time()
        return self._write("marca", now - self.lookback_s, now, "(botón Clip)", exact=False)

    def _last_id(self) -> int:
        """Ids continue after a controller restart within the same session."""
        if not self._session or not self._session[0].with_suffix(".jsonl").exists():
            return 0
        lines = self._session[0].with_suffix(".jsonl").read_text(encoding="utf-8").splitlines()
        return len([l for l in lines if l.strip()])

    def _write(self, kind: str, start_wall: float, end_wall: float, said: str, exact: bool) -> dict:
        rec_start, stream_start = self._record_pos_at(start_wall)
        rec_end, stream_end = self._record_pos_at(end_wall)
        ctx = self.context_fn()
        base = self._session_file()
        self.count = self._last_id() + 1  # per session, survives restarts
        entry = {
            "id": self.count,
            "tipo": kind,
            "exacto": exact,  # False: start is only a search window for post-production
            "grabacion_inicio": s_to_tc(rec_start) if rec_start is not None else None,
            "grabacion_fin": s_to_tc(rec_end) if rec_end is not None else None,
            "stream_inicio": s_to_tc(stream_start) if stream_start is not None else None,
            "stream_fin": s_to_tc(stream_end) if stream_end is not None else None,
            "hora_inicio": datetime.fromtimestamp(start_wall).isoformat(timespec="seconds"),
            "hora_fin": datetime.fromtimestamp(end_wall).isoformat(timespec="seconds"),
            "duracion_s": round(end_wall - start_wall, 1),
            "juego": ctx.get("juego"),
            "escena": ctx.get("escena"),
            "fase": ctx.get("fase"),  # escaleta phase/block: what segment the clip came from
            "bloque": ctx.get("bloque"),
            "orden": said,
            "transcripcion": self._transcript(start_wall, end_wall),
            "indicacion": {
                "marca": f"El fin es exacto (justo antes de la orden). El inicio NO es exacto: "
                         f"buscar el comienzo del momento dentro de los {int(self.lookback_s)} s "
                         f"anteriores usando la transcripción.",
                "duracion": "Inicio y fin exactos: los segundos pedidos antes de la orden.",
                "rango": "Inicio y fin exactos marcados por Morris (empieza/termina clip).",
            }[kind],
        }
        with open(base.with_suffix(".jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        with open(base.with_suffix(".md"), "a", encoding="utf-8") as f:
            f.write(f"## Clip {entry['id']} — {kind}{' (exacto)' if exact else ''}\n"
                    f"- Grabación: {entry['grabacion_inicio']} → {entry['grabacion_fin']} "
                    f"({entry['duracion_s']} s)\n"
                    f"- Juego/escena: {entry['juego']} / {entry['escena']}\n"
                    f"- Escaleta: {entry['fase'] or '-'} / {entry['bloque'] or '-'}\n"
                    f"- Orden: {said}\n- Indicación: {entry['indicacion']}\n"
                    f"- Transcripción: {entry['transcripcion'] or '(sin voz)'}\n\n")
        log.info("Clip %s (%s) %s → %s", entry["id"], kind, entry["grabacion_inicio"],
                 entry["grabacion_fin"])
        return entry
