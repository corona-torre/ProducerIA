"""Background context for Chayo: current game + its dossier, and what Morris is talking about.

- Game: the host bridge reports the foreground window; a title that stays in front for a
  while and is not a known app (OBS, browser, Discord…) is taken as the game. It can also be
  set by hand (/game?name=…). Each game gets a web-researched dossier, cached a few days.
- Topic: every few minutes the local LLM summarizes the recent transcript in one sentence.
"""
import json
import logging
import re
import threading
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("context")

# Foreground apps that are never "the game"
NOT_GAMES = re.compile(
    r"obs|discord|chrome|brave|edge|firefox|explorer|stream ?deck|spotify|code|cursor|claude"
    r"|terminal|powershell|cmd\.exe|task ?manager|administrador de tareas|steam$|steamwebhelper"
    r"|epic ?games|launcher|social ?stream|vlc|whatsapp|telegram|voicemeeter|g ?hub|synapse"
    r"|nvidia|elgato|camera hub|control center|aitum|settings|configuración|tiktok live"
    r"|bloc de notas|notepad|\.txt\b|\bword$|microsoft word|excel|powerpoint|acrobat|\.pdf\b"
    r"|^paint$|^fotos$|^photos$|calculadora|calculator|outlook|correo|microsoft teams"
    r"|zoom workplace|slack|notion|obsidian|mspaint|winword|photos.exe",
    re.IGNORECASE)


# Only things that are really games count: installed from a game store / games folder, or a
# fullscreen window. Anything else (DBeaver, an editor, a browser…) is never "the game".
GAME_PATH = re.compile(
    r"steamapps[\\/]common|epic games|[\\/]xboxgames[\\/]|windowsapps|gog galaxy[\\/]games|[\\/]gog games|"
    r"riot games|battle\.net|blizzard|ubisoft|ea games|electronic arts|rockstar games|[\\/]games[\\/]|"
    r"[\\/]juegos[\\/]", re.IGNORECASE)


class Context:
    def __init__(self, gemini_url: str, llm_url: str, llm_model: str, heard, data_dir: Path,
                 cfg: dict):
        self.gemini_url, self.llm_url, self.llm_model = gemini_url, llm_url, llm_model
        self.heard, self.cfg = heard, cfg
        self.dir = data_dir / "dossiers"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.game: str | None = None
        self.dossier: str = ""
        self.topic: str = ""
        self._candidate: tuple[str, float] | None = None  # (title, first seen)
        # The current game survives controller restarts (a restart mid-stream lost the dossier
        # and Chayo started inventing facts) — but only within the same session: Morris plays a
        # different game (or none) each day, and October's "Wardogs" was assumed weeks later.
        self._state = data_dir / "current_game.txt"
        if (self._state.exists() and time.time() - self._state.stat().st_mtime < 8 * 3600
                and (saved := self._state.read_text(encoding="utf-8").strip())):
            self.set_game(saved)
        threading.Thread(target=self._topic_loop, daemon=True).start()

    # --- game ---
    def on_window(self, title: str, exe: str, path: str = "", fullscreen: bool = False):
        """Called by the bridge when the foreground window changes."""
        name = clean_title(title)
        is_game = bool(GAME_PATH.search(path or "")) or fullscreen
        if not name or not is_game or NOT_GAMES.search(f"{title} {exe}"):
            self._candidate = None
            return
        if self._candidate is None or self._candidate[0] != name:
            self._candidate = (name, time.time())
        elif time.time() - self._candidate[1] >= self.cfg.get("game_confirm_s", 60):
            self.set_game(name)

    def set_game(self, name: str):
        name = clean_title(name)  # also covers names restored from disk or typed by hand
        if not name or name == self.game:
            return
        self.game = name
        self._state.write_text(name, encoding="utf-8")
        log.info("Juego actual: %s", name)
        threading.Thread(target=self._load_dossier, args=(name,), daemon=True).start()

    def prepare(self, name: str):
        """Set the game and wait for its dossier (escaleta generation needs it now)."""
        name = clean_title(name)
        if not name:
            return
        if name != self.game:
            self.game, self.dossier = name, ""
            self._state.write_text(name, encoding="utf-8")
            log.info("Juego actual (preparación): %s", name)
        if not self.dossier:
            self._load_dossier(name)

    def _load_dossier(self, name: str):
        path = self.dir / (re.sub(r"[^\w\- ]", "", name).strip() + ".md")
        max_age = self.cfg.get("dossier_days", 3) * 86400
        if path.exists() and time.time() - path.stat().st_mtime < max_age:
            self.dossier = path.read_text(encoding="utf-8")
            log.info("Expediente de '%s' desde caché", name)
            return
        for attempt, wait in enumerate((0, 15, 60), 1):  # Google sometimes answers 503 "high demand"
            time.sleep(wait)
            try:
                req = urllib.request.Request(f"{self.gemini_url}/research",
                                             data=json.dumps({"topic": name}).encode(),
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=120) as r:
                    summary = json.load(r)["summary"]
                if summary and self.game == name:
                    path.write_text(summary, encoding="utf-8")
                    self.dossier = summary
                    log.info("Expediente de '%s' investigado (%d caracteres)", name, len(summary))
                return
            except Exception as e:
                log.warning("No se pudo investigar '%s' (intento %d): %s", name, attempt, e)
        if path.exists():  # stale dossier beats none
            self.dossier = path.read_text(encoding="utf-8")
            log.info("Usando expediente viejo de '%s'", name)

    # --- topic ---
    def _topic_loop(self):
        while True:
            time.sleep(self.cfg.get("topic_every_s", 180))
            window = time.time() - self.cfg.get("topic_every_s", 180) * 2
            lines = [h["text"] for h in self.heard if h["end"] >= window]
            if len(lines) < 3:
                continue
            try:
                self.topic = self._summarize(lines[-20:])
                log.info("Tema: %s", self.topic)
            except Exception as e:
                log.warning("No se pudo resumir el tema: %s", e)

    def _summarize(self, lines: list[str]) -> str:
        body = {
            "model": self.llm_model, "think": False, "stream": False,
            "options": {"num_predict": 50, "temperature": 0.2},
            "messages": [{"role": "user", "content":
                          "Resume en UNA frase corta, en tercera persona, de qué está hablando el "
                          "streamer Morris en estas frases (sin opinar):\n"
                          + "\n".join(f"- {l[:200]}" for l in lines)}],
        }
        req = urllib.request.Request(f"{self.llm_url}/api/chat", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.load(r)["message"]["content"].strip()

    def as_dict(self) -> dict:
        return {"juego": self.game, "tema": self.topic}


def clean_title(title: str) -> str:
    """'ARC Raiders  - DX12' -> 'ARC Raiders'.

    Some games (ARC Raiders) pad their window title with invisible zero-width characters,
    so Unicode format characters (category Cf) are removed first.
    """
    import unicodedata
    title = "".join(c for c in title if unicodedata.category(c) != "Cf")
    t = re.split(r"\s+[-|–]\s+|\s{2,}", title.strip())[0]
    # Odd spaces (NBSP…) made "ARC Raiders" look like a new game and skip the cached dossier
    return " ".join(t.split())[:60]
