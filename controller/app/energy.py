"""Energy push: keeps Morris talking and lively while live (small audiences leave on silence).

Signals (only while listening, i.e. streaming/recording):
- silence:  nothing transcribed for `silence_s`.
- low:      recent voice loudness clearly below Morris' own average this session, or very
            few words per minute.
- stale:    same topic/scene for `stale_s`.
Each push is one concrete, actionable idea composed by Gemini from the current context,
spoken only to the headset, never while he talks, at most every `cooldown_s`.
"""
import logging
import statistics
import threading
import time

log = logging.getLogger("energy")

PUSH_PROMPTS = {
    "silence": (
        "Morris lleva {silent} segundos callado en vivo y la audiencia se va si hay silencio. "
        "Dale UNA idea concreta y fácil para hablar YA (algo del juego, una anécdota, una "
        "pregunta para la raza), en una frase corta y con energía."
    ),
    "low": (
        "Morris trae la energía baja (voz apagada, habla poco). Empújalo con UNA frase corta "
        "y contagiosa: un reto para la raza, un disparate para decir o una exageración "
        "divertida sobre lo que está pasando. Nada de regaños."
    ),
    "stale": (
        "Morris lleva {minutes} minutos en lo mismo ({topic}). Sugiérele UN cambio de "
        "dinámica concreto (reto, pregunta a la raza, cambiar de estrategia en el juego)."
    ),
}
SEED_BANK = {"silence": "ideas_silencio", "low": "ideas_energia", "stale": "ideas_cambio"}
SILENCE_CYCLE = ("entrevista", "comodin", "entrevista", "idea")


class Energy:
    def __init__(self, heard, listening_fn, context_fn, chayo, cfg: dict):
        self.heard, self.listening_fn, self.context_fn = heard, listening_fn, context_fn
        self.chayo, self.cfg = chayo, cfg
        self.last_push = 0.0
        self.levels: list[float] = []  # loudness per utterance this session
        self.topic_since: tuple[str, float] = ("", time.time())
        self.enabled = cfg.get("enabled", True)
        self.silence_hook = lambda: False  # set by the escaleta: comodín instead of a generic push
        self.memory = None  # set by main: what Chayo knows about Morris (interview questions)
        self._silences = 0
        threading.Thread(target=self._loop, daemon=True).start()

    def on_utterance(self, rms: float | None):
        if rms:
            self.levels.append(rms)
            self.levels = self.levels[-400:]

    def _loop(self):
        while True:
            time.sleep(5)
            try:
                if self.enabled and self.listening_fn():
                    self._check()
                else:
                    self.levels.clear()  # a new session gets a fresh baseline
            except Exception as e:
                log.warning("Push de energía falló: %s", e)

    def _check(self):
        now = time.time()
        if now - self.last_push < self.cfg.get("cooldown_s", 120):
            return
        last_end = max((h["end"] for h in self.heard), default=0)
        silent = now - last_end
        ctx = self.context_fn()
        topic = ctx.get("tema") or ""
        if topic != self.topic_since[0]:
            self.topic_since = (topic, now)

        reason = None
        if last_end and silent >= self.cfg.get("silence_s", 30):
            reason, fmt = "silence", {"silent": int(silent)}
        elif self._low_energy(now):
            reason, fmt = "low", {}
        elif topic and now - self.topic_since[1] >= self.cfg.get("stale_s", 600):
            reason, fmt = "stale", {"minutes": int((now - self.topic_since[1]) / 60),
                                    "topic": topic}
            self.topic_since = (topic, now)
        if not reason:
            return
        if silent < 2:  # he is talking right now
            return
        if reason == "silence":
            # Silences rotate: personal question, today's comodín, question, idea. The question
            # is what gets him talking about himself (and feeds the memory for next streams).
            turn = SILENCE_CYCLE[self._silences % len(SILENCE_CYCLE)]
            self._silences += 1
            if turn == "entrevista" and self.interview(ctx, int(silent)):
                return
            if turn in ("entrevista", "comodin") and self.silence_hook():
                self.last_push = time.time()
                return
        self.push(reason, PUSH_PROMPTS[reason].format(**fmt), ctx)

    def interview(self, ctx: dict, silent: int) -> bool:
        """Chayo asks Morris one personal question (seeded from 100+), never one already answered."""
        if not self.chayo.can_reply:
            return False
        seed = self.chayo.line("preguntas_personales", "")
        known = self.memory.context(12) if self.memory else ""
        game = ctx.get("juego") or ""
        prompt = (
            f"Morris lleva {silent} segundos callado en vivo"
            + (f" jugando {game}" if game else "") + ". Hazle UNA pregunta PERSONAL corta "
            "(máximo 15 palabras) para que platique de él mientras juega; que sea fácil de contestar "
            "con una historia o una opinión, nada íntimo ni sensible (ni dónde vive, ni dinero, ni "
            "pareja, ni salud). Solo la pregunta, sin preámbulo.\n"
            + (f"Pregunta base (adáptala a lo que está pasando si se puede): {seed}\n" if seed else "")
            + (f"Lo que ya sabes de él (NO le preguntes esto otra vez; una de cada tres veces, en "
               f"lugar de la pregunta base, retoma algo de aquí: 'la otra vez contaste que…, ¿y…?'):\n"
               f"{known}\n" if known else "")
        )
        if not self.chayo.reply(prompt):
            return False
        self.last_push = time.time()
        if self.memory and seed:
            self.memory.asked(seed)
        log.info("Pregunta personal (%s)", seed[:60])
        return True

    def _low_energy(self, now: float) -> bool:
        window = now - 180
        recent = [h for h in self.heard if h["end"] >= window]
        words = sum(len(h["text"].split()) for h in recent)
        # Words-per-minute only means something after 3 min of talking (it fired at 10 s)
        session_start = min((h["start"] for h in self.heard), default=now)
        if now - session_start < 180:
            return False
        if len(self.levels) >= 20:
            baseline = statistics.median(self.levels)
            last = [x for x in self.levels[-6:]]
            if last and statistics.mean(last) < baseline * self.cfg.get("low_ratio", 0.6):
                return True
        return bool(recent) and words < self.cfg.get("min_words_3min", 60)

    def push(self, reason: str, instruction: str, ctx: dict):
        if not self.chayo.can_reply:  # needs a voice backend that composes (Gemini)
            return
        ctx_text = ", ".join(f"{k}: {v}" for k, v in ctx.items() if v)
        recent = " / ".join(h["text"][:120] for h in list(self.heard)[-4:])
        # A different seed idea each time (100+ per reason): without it Gemini kept suggesting
        # "pregúntale a la raza qué arma prefieren" over and over
        seed = self.chayo.line(SEED_BANK[reason], "")
        prompt = (f"Situación del stream: {ctx_text}\nLo último que dijo Morris: {recent}\n\n"
                  f"{instruction}\n"
                  + (f"Idea base para hoy (adáptala a lo que está pasando, no la leas literal): {seed}\n"
                     if seed else "")
                  + "No menciones que es un aviso automático.")
        if self.chayo.reply(prompt):
            self.last_push = time.time()
            log.info("Push de energía (%s)", reason)
