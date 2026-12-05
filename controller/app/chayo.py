"""Chayo: picks a line, asks the voice backend for audio, queues it for the host audio bridge.

Backends:
- "local":  Qwen3-TTS service (GPU) returns a whole WAV.
- "gemini": Gemini Live service streams audio; the bridge receives a stream URL and plays
            chunks as they arrive. Gemini can also compose the answer itself ("reply").
"""
import json
import logging
import queue
import random
import threading
import time
import urllib.request
from pathlib import Path

import yaml

log = logging.getLogger("chayo")


class Chayo:
    def __init__(self, voice_url: str, cfg: dict, backend: str = "local",
                 gemini_url: str = "", gemini_public_url: str = ""):
        self.voice_url, self.cfg, self.backend = voice_url, cfg, backend
        self.gemini_url, self.gemini_public_url = gemini_url, gemini_public_url
        self.jobs: queue.Queue[tuple[str, str, str, bool]] = queue.Queue()  # mode, text, question, search
        self.audio: queue.Queue[bytes | dict] = queue.Queue(maxsize=5)
        self.bags: dict[str, list[str]] = {}
        self.last: dict[str, str] = {}
        threading.Thread(target=self._worker, daemon=True).start()

    def load_phrases(self, path: Path):
        """config/frases.yaml (100+ lines per interaction) overrides the events in chayo.yaml."""
        try:
            extra = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except OSError:
            return
        self.cfg["events"] = {**self.cfg.get("events", {}),
                              **{k: v for k, v in extra.items() if isinstance(v, list) and v}}
        self.bags.clear()
        log.info("Frases cargadas: %d interacciones", len(self.cfg["events"]))

    def line(self, key: str, default: str, **fmt) -> str:
        """A varied line for a fixed interaction, falling back to `default` if the bank lacks it."""
        try:
            return self.pick(key).format(**fmt)
        except (KeyError, IndexError, ValueError):
            return default.format(**fmt)

    def pick(self, event: str) -> str:
        """Shuffle bag: no line repeats until every line of the event was used."""
        lines = self.cfg["events"][event]  # KeyError -> 404 upstream
        bag = self.bags.get(event)
        if not bag:
            bag = random.sample(lines, len(lines))
            # avoid the reshuffle putting the previous line first
            if len(bag) > 1 and bag[-1] == self.last.get(event):
                bag[0], bag[-1] = bag[-1], bag[0]
            self.bags[event] = bag
        line = bag.pop()
        self.last[event] = line
        return line

    def _enqueue(self, mode: str, text: str, question: str = "", search: bool = False) -> bool:
        """Drop the request if two are already waiting (stale comments are noise)."""
        if self.jobs.qsize() + self.audio.qsize() >= 2:
            log.info("Chayo ocupada, descartada: %s", text[:80])
            return False
        self.jobs.put((mode, text, question, search))
        return True

    def say(self, text: str) -> bool:
        """Speak this exact line."""
        return self._enqueue("say", text)

    def reply(self, prompt: str, question: str = "", search: bool = False) -> bool:
        """Let the voice backend compose and speak the answer (Gemini only)."""
        return self._enqueue("reply", prompt, question, search)

    @property
    def can_reply(self) -> bool:
        return self.backend == "gemini"

    def next_audio(self) -> bytes | dict | None:
        try:
            return self.audio.get_nowait()
        except queue.Empty:
            return None

    def voice_ready(self) -> bool:
        url = self.gemini_url if self.backend == "gemini" else self.voice_url
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=2) as r:
                health = json.load(r)
            return True if self.backend == "gemini" else health.get("ready", False)
        except Exception:
            return False

    def _post(self, url: str, payload: dict, timeout: float):
        req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
        return urllib.request.urlopen(req, timeout=timeout)

    def _worker(self):
        while True:
            mode, text, question, search = self.jobs.get()
            try:
                if self.backend == "gemini":
                    # Generation starts now on the Gemini service; the bridge streams it.
                    job = {"mode": mode, "text": text, "question": question, "search": search}
                    with self._post(f"{self.gemini_url}/jobs", job, 10) as r:
                        item: bytes | dict = {
                            "stream": f"{self.gemini_public_url}/stream/{json.load(r)['id']}",
                            "t": time.time(),  # the bridge skips answers that waited too long
                        }
                else:
                    with self._post(f"{self.voice_url}/tts", {"text": text}, 60) as r:
                        item = r.read()
                if self.audio.full():  # stale audio is worse than none
                    self.audio.get_nowait()
                self.audio.put(item)
            except Exception as e:
                log.warning("Voz no disponible (%s): %s", e, text[:80])
