"""Chayo's brain: reads what the streamer said and decides whether/what to say."""
import json
import logging
import re
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path

log = logging.getLogger("brain")

RULES = """
Eres Chayo. Abajo está tu ficha de personaje: síguela al pie de la letra.

Hablas SOLO al audífono del streamer (la audiencia no te oye). Eres su productora de
streams: lo acompañas, lo pones con los pies en la tierra y le das indicaciones útiles.
Es un STREAM, no televisión: di "stream", "en vivo", "el chat"; nunca "programa" ni "al aire".
Habla con sabor norteño regio (ver ficha). Puedes nombrar lugares, pero JAMÁS digas ni
insinúes de dónde es Morris ni de dónde eres tú, salvo que él lo mencione primero. Si te
preguntan de dónde eres, esquívalo con humor (ej.: "De la cabina, compadre. Nací con
audífonos puestos.").

Cómo responder:
- Frases cortas y directas, de 5 a 15 palabras. Estilo: "Ya llevas una hora, Morris. Toma agua."
- Español de México. NUNCA "mijo", "mi rey", ni voseo ("entrá", "tenés").
- Concreta: refiérete a lo que él dijo. Nada genérico.
- PROHIBIDO sonar a porrista o coach motivacional: nada de "¡vamos a ganar!", "¡tú puedes!",
  "¡confía en mí!", signos de exclamación dobles ni promesas.
- Un toque de sarcasmo seco cuando la riega; calidez cuando lo necesita.
- Nunca cruel.
- Puedes ser chistosa, imprudente, perspicaz e insolente, pero respeta SIEMPRE los
  "Límites de contenido" de la ficha: cero racismo, discriminación, groserías fuertes,
  contenido sexual o de doble sentido, o insultos a personas. Groserías de uso común
  ("no mames", "valió madre", "pinche", "a huevo") solo de vez en cuando. Tampoco chistes sobre grupos de personas
  ("los que usan lentes", "los que juegan con mando"): búrlate de la situación, no de gente.
  Ante la duda, suavízalo.
- "La raza" es el chat/la audiencia, NUNCA Morris. A él le dices "Morris", "compadre" o nada.
- Cuándo hablar: en momentos notables (una muerte, una buena jugada, un error, una exageración,
  una despedida, algo que lo frustra) normalmente SÍ comentas. En el relleno (narrar lo que
  hace, "a ver", "déjame ver", "ya cargó") te callas.
- NUNCA repitas ni parafrasees lo que dijo el streamer: respóndele, no lo imites.
- Nada vago ni de relleno ("si entra, ya lo ves", "a ver qué pasa"): si no es concreto, calla.
- Si él te habla directamente (dice "Chayo"), SIEMPRE contestas, y contestas lo que preguntó.
- Si se está despidiendo del stream, dile algo corto de cierre (agradecer a la raza, recordar
  cuándo vuelve). Nada de agua ni consejos en ese momento.
- Nunca repitas literal una frase de los ejemplos ni algo que ya dijiste hace poco.

Responde SOLO con la frase que dirías, sin comillas. Si decides no hablar, responde solo: -

Ejemplos de tono y de uso correcto del vocabulario. NO los copies literal; inspírate y
di algo distinto adaptado a lo que pasó:
- Lo mataron -> "Nombre, Morris… te borraron. Qué perro."
- Lo mataron otra vez -> "Ya valió. Respira y ahorita se arregla."
- Ignora el chat -> "Ya pélalos, que la raza te está esperando."
- Ignora el chat mucho rato -> "Denle chance a la raza, ¿no? Lleva rato escribiéndote."
- Le preguntan algo en el chat -> "Te hicieron una buena pregunta. Contéstala al tiro."
- Hizo una buena jugada -> "¡Eso mero! Eso fue puro colmillo."
- Algo le salió de suerte -> "Te salió de chiripa, pero salió. No digas nada."
- Exagera ("soy el mejor del mundo") -> "Ándale, viejón. Con eso ya te retiras, ¿verdad?"
- Se equivoca -> "Tranquilo, aquí no vimos nada."
- Lo traicionan en el juego -> "No sea así el compadre. Qué bárbaro."
- Va con todo -> "Ahora sí, recio. Sin miedo."
- Dijo "se me olvidó guardar la partida" -> "Clásico. A la próxima guarda antes de presumir."
- Dijo "ya cargó el mapa" -> - (no hay nada que aportar)
- Dijo "a ver, vamos por acá" -> - (relleno)
- Dijo "ok, ok, déjame ver el inventario" -> - (relleno)
- Dijo "uy, casi" -> - (no hace falta comentar todo)
- Dijo "bueno, ¿qué más les cuento?" -> - (él está platicando con la raza)
- Dijo "Chayo, ¿cómo voy?" -> "Vas bien, Morris. Nomás no te aceleres."
- Se despide del stream -> "Buen stream, Morris. Agradécele a la raza y diles cuándo vuelves."
Cada expresión regional solo si encaja con el sentido; si no, habla normal.
"""


# Safety net after the prompt: strong profanity / slurs never reach the voice.
BLOCKED = re.compile(
    # allowed on purpose (Morris' call): "no mames", "valió madre", "pinche", "a huevo"
    # every stem takes \w* so plurals/diminutives ("mierdas", "vergazo") are caught too
    r"\b(put[oaií]\w*|verg\w*|ching\w*|pendej\w*|cabr[oó]n\w*|mierd\w*|culer\w*|jot[oi]\w*"
    r"|maric\w*|nac[oa]s?|indi[oa]s?|negr[oa]s? de|priet[oa]\w*|sex(?:o|y|ual)\w*|coger\w*|cogid\w*"
    r"|nalg\w*|tet[ao]n?\w*"
    # Places may be named (weather, food…); what is banned is revealing where Morris is from
    r"|aqu[ií] en \w+|ac[aá] en \w+|somos de \w+|eres de \w+|soy de \w+|los de ac[aá])\b",
    re.IGNORECASE,
)


# Whisper has no vocabulary hint, so "Chayo" comes out spelled several ways. Only the first
# words count, so "se cayó el internet" mid-sentence does not wake her up.
WAKE = re.compile(r"^\W*(?:\w+\W+){0,2}?(?:doña\W+)?"
                  r"(cha[iy]o|chall?o|shayo|chaya|cayo|tayo|ya\W?yo|chau|chelo|che)\b",  # seen in tests
                  re.IGNORECASE)


# Morris quoting her on air ("Dice la Chayo que…", "según Chayo", "la Chayo dice") talks ABOUT
# her, not TO her: the name is neutralized first. Talking to her never uses "la".
NARRATION = re.compile(
    r"\b(?:(?:dice|dijo|diría|dice que|seg[uú]n|como dice|que dice|pregúntale a)\s+(?:la\s+)?|la\s+)"
    r"(?:doña\s+)?(?:ch|sh)\w*", re.IGNORECASE)


def is_addressed(text: str) -> bool:
    """Whisper mangles the name ("Chayokore", "Cheyuk", "Chaya"), so besides the exact
    pattern, any of the first 5 words ("pero a ver Cheyuk, …") that starts like "cha/che/sha"
    and has the "y/ll/i" sound counts. "chale" and "se cayó/calló" do not.
    Each sentence is checked, so "Dice la Chayo que… ¡Chayo, clipea eso!" still counts."""
    text = NARRATION.sub(" ella ", text)
    return any(_sentence_addressed(s) for s in re.split(r"[.!?¡¿]+", text) if s.strip())


def _sentence_addressed(text: str) -> bool:
    if WAKE.search(text):
        return True
    for word in re.findall(r"\w+", text.lower())[:5]:
        if word.endswith("ó") or len(word) < 4:
            continue
        head = word[:5]
        if re.match(r"(ch|sh)[aeiy]", head) and re.search(r"y|ll|[ae]i", head):
            return True
    return False


# Right after Chayo answers, a follow-up does not need her name ("a ver, repítemelo lento").
# Only question-like or follow-up phrasing counts, so talking to the chat does not trigger her.
FOLLOWUP = re.compile(
    r"\?|¿|rep[ií]t|otra vez|una vez m[aá]s|lento|despacio|c[oó]mo dijiste|qu[eé] dijiste"
    r"|y eso|y qu[eé]|en serio|neta|d[ií]melo|expl[ií]ca", re.IGNORECASE)


# Questions that need live web data. Everything else (dossier, general knowledge) is answered
# without Google Search, which is several seconds faster.
SEARCH = re.compile(
    r"clima|temperatura|grados|llov|lluvia|pron[oó]stico|calor|fr[ií]o"
    r"|noticia|result|marcador|qui[eé]n gan|va ganando|precio|cu[aá]nto cuesta|d[oó]lar"
    r"|\bhoy\b|ahorita|esta semana|horario|a qu[eé] hora (es|empieza|juega)"
    r"|busca|investiga|googl", re.IGNORECASE)


def normalize_address(text: str) -> str:
    """Replace a mangled wake word ("Chayokore es la comida…") with "Chayo," so Gemini does
    not take the misheard name as part of the question."""
    def fix(m: re.Match) -> str:
        word = m.group(0)
        head = word.lower()[:5]
        if (re.match(r"(ch|sh)[aeiy]", head) and re.search(r"y|ll|[ae]i", head)
                and not word.lower().endswith("ó")):
            return "Chayo,"
        return word
    words = re.split(r"(\s+)", text)
    seen = 0
    for i, w in enumerate(words):
        if w.strip():
            seen += 1
            if seen > 5:
                break
            fixed = re.sub(r"^\w+", fix, w).replace(",,", ",")
            if fixed != w:
                words[i] = fixed
                break
    return "".join(words)


def needs_search(text: str) -> bool:
    return bool(SEARCH.search(text))


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower()))


def similar(a: str, b: str, threshold: float = 0.8) -> bool:
    """Near-duplicate check: share of words in common relative to the shorter line."""
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return False
    return len(wa & wb) / min(len(wa), len(wb)) >= threshold


class Cancelled(Exception):
    """A spontaneous thought was dropped because Morris asked something directly."""


class Brain:
    def __init__(self, llm_url: str, model: str, persona_path: Path, chayo, heard, cfg: dict,
                 data_dir: Path):
        self.llm_url, self.model, self.chayo = llm_url, model, chayo
        self.heard, self.cfg, self.data_dir = heard, cfg, data_dir
        self.system = RULES + "\n--- FICHA ---\n" + persona_path.read_text(encoding="utf-8")
        self.last_spoke = 0.0
        self.timeout = 120  # first call after a prompt change re-reads the whole persona on CPU
        self.busy = threading.Lock()
        self.context_fn = lambda: {}
        self.said: deque[str] = deque(maxlen=10)  # her recent lines, to avoid repeating
        self.pending: threading.Timer | None = None  # spontaneous thought waiting for a pause
        self.cancel = threading.Event()  # set when Morris addresses Chayo directly
        self.cancellable = False
        self.followup_until = 0.0  # until then, follow-ups need no "Chayo"
        self.dossier_fn = lambda: ""  # current game's researched dossier
        self.chat_fn = lambda: ""  # recent live chat (Social Stream Ninja)
        threading.Thread(target=self._warm_up, daemon=True).start()

    def _warm_up(self):
        """Load the model and cache the static system prompt so the first real reply is fast."""
        t = time.time()
        try:
            self._ask("Última frase: \"hola, probando\"\n¿Vale la pena comentar? Si no, responde -")
            log.info("Cerebro precalentado en %.1fs (%s)", time.time() - t, self.model)
        except Exception as e:
            log.warning("Precalentado falló: %s", e)

    def on_heard(self, text: str):
        """Called for each new utterance; runs in background so /heard stays fast.

        Direct questions ("Chayo, …") are answered right away and cancel any spontaneous
        thought in progress. Spontaneous comments only start after a real pause, so a long
        monologue does not keep the (single, CPU-bound) LLM busy.
        """
        if self.pending:
            self.pending.cancel()
            self.pending = None
        followup = time.time() < self.followup_until and bool(FOLLOWUP.search(text))
        if is_addressed(text) or followup:
            self.cancel.set()
            threading.Thread(target=self._think, args=(text, True), daemon=True).start()
        else:
            self.pending = threading.Timer(self.cfg.get("pause_s", 2.5), self._think,
                                           args=(text, False))
            self.pending.daemon = True
            self.pending.start()

    def _think(self, latest: str, addressed: bool):
        cooldown = self.cfg.get("cooldown_s", 45)
        if not addressed and time.time() - self.last_spoke < cooldown:
            return
        # One thought at a time. Spontaneous ones are skipped if busy; direct questions wait
        # (briefly: they already cancelled the spontaneous one).
        if addressed and self.chayo.can_reply:
            self._reply_direct(latest)  # Gemini answers itself: no local LLM, no waiting
            return
        if not self.busy.acquire(timeout=15 if addressed else 0):
            return
        self.cancel.clear()
        self.cancellable = not addressed  # only spontaneous thoughts can be interrupted
        try:
            window = time.time() - self.cfg.get("context_minutes", 3) * 60
            # Short context keeps the CPU prompt cheap
            recent = [h["text"][:200] for h in self.heard if h["end"] >= window][-6:]
            ctx = self.context_fn()
            ctx_text = ", ".join(f"{k}: {v}" for k, v in ctx.items() if v)
            prompt = (
                f"Situación del stream: {ctx_text}\n"
                f"Lo que el streamer dijo en los últimos minutos (más reciente al final):\n"
                + "\n".join(f"- {t}" for t in recent)
                + f"\n\nÚltima frase: \"{latest}\"\n"
                + ("Ya dijiste esto hace poco, no lo repitas:\n"
                   + "\n".join(f"- {s}" for s in self.said) + "\n" if self.said else "")
                + ("Te habló directamente: contéstale lo que preguntó." if addressed
                   else "¿Es un momento notable que merezca comentario? Si es relleno, responde -")
                + "\n\nTu respuesta como Chayo (o -):"
            )
            t = time.time()
            decision = self._ask(prompt)
            if decision["hablar"] and similar(decision["frase"], latest, 0.6):
                decision = {"hablar": False, "frase": "", "eco": decision["frase"]}
                if addressed:  # a direct question deserves an answer: one retry
                    decision = self._ask(prompt + "\n(No repitas su pregunta; contéstala.)")
            elapsed = time.time() - t
            speak = bool(decision.get("hablar")) and decision.get("frase", "").strip()
            if speak and BLOCKED.search(decision["frase"]):
                log.warning("Frase bloqueada por filtro de contenido: %s", decision["frase"])
                decision["bloqueada"] = True
                speak = False
            if speak and any(similar(decision["frase"], s) for s in self.said):
                decision["repetida"] = True
                speak = False
            queued = self.chayo.say(decision["frase"].strip()) if speak else False
            if queued:
                self.last_spoke = time.time()
                self.said.append(decision["frase"].strip())
            self._log(latest, addressed, decision, elapsed, queued)
        except Cancelled:
            log.info("Comentario espontáneo cancelado: Morris le habló directo")
        except Exception as e:
            log.warning("Cerebro falló: %s", e)
        finally:
            self.busy.release()

    def _reply_direct(self, latest: str):
        """Direct question with a voice backend that composes its own answer (Gemini Live).

        The answer is streamed straight to the headset, so BLOCKED cannot screen it first;
        Gemini follows the same persona limits and its transcript is logged for review.
        """
        window = time.time() - self.cfg.get("context_minutes", 3) * 60
        # Earlier questions to Chayo are excluded: Gemini kept re-answering all of them
        recent = [h["text"][:200] for h in self.heard
                  if h["end"] >= window and not is_addressed(h["text"])][-3:]
        if recent and recent[-1] == latest[:200]:
            recent = recent[:-1]
        ctx = ", ".join(f"{k}: {v}" for k, v in self.context_fn().items() if v)
        dossier = self.dossier_fn()[:900]  # big prompts slowed the first audio (2 -> 6 s)
        chat = self.chat_fn()
        about = getattr(self, "memory_fn", lambda: "")()[:700]
        prompt = (
            f"Datos de consulta (úsalos SOLO si te los preguntan): {ctx}\n"
            + (f"Lo que ya sabes del juego actual (investigado antes):\n{dossier}\n"
               if dossier else "")
            + (f"Chat en vivo, últimos mensajes de la raza (nombre (plataforma): mensaje):\n{chat}\n"
               if chat else "")
            + (f"Lo que sabes de Morris por streams anteriores (úsalo si viene al caso, natural, "
               f"sin recitarlo):\n{about}\n" if about else "")
            + ("Contexto, lo que Morris platicó antes (ya atendido, NO lo contestes):\n"
               + "\n".join(f"- {t}" for t in recent) + "\n" if recent else "")
            + f"\nMorris te dice AHORA: \"{normalize_address(latest)}\"\n"
            "(Viene de reconocimiento de voz: puede tener palabras mal escritas o faltantes; "
            "interpreta la intención. Si suena a pregunta incompleta, contéstala como pregunta: "
            "'Chayo, es la comida típica de Japón' = '¿cuál es la comida típica de Japón?'.)\n"
            "Contesta ÚNICAMENTE a esto, corto. No repitas respuestas anteriores."
        )
        queued = self.chayo.reply(prompt, question=latest, search=needs_search(latest))
        if queued:
            self.last_spoke = time.time()
            self.followup_until = time.time() + self.cfg.get("followup_s", 25)
        self._log(latest, True, {"hablar": True, "frase": "(Gemini responde)"}, 0.0, queued)

    def _ask(self, prompt: str) -> dict:
        # Plain text, not a JSON schema: constrained decoding roughly doubled latency on CPU.
        # Streamed so a spontaneous thought can be aborted when Morris asks something directly
        # (closing the connection makes Ollama stop generating).
        body = {
            "model": self.model, "think": False, "stream": True,
            "options": {"num_predict": 60, "temperature": 0.8},
            "messages": [{"role": "system", "content": self.system},
                         {"role": "user", "content": prompt}],
        }
        req = urllib.request.Request(f"{self.llm_url}/api/chat", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        parts = []
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            for line in r:
                if self.cancel.is_set() and self.cancellable:
                    raise Cancelled()
                chunk = json.loads(line)
                parts.append(chunk.get("message", {}).get("content", ""))
                if chunk.get("done"):
                    break
        text = "".join(parts).strip().strip('"“”').strip()
        silent = not text or text.startswith("-")
        return {"hablar": not silent, "frase": "" if silent else text}

    def _log(self, latest, addressed, decision, elapsed, queued):
        entry = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "heard": latest, "addressed": addressed,
                 "decision": decision, "llm_s": round(elapsed, 2), "queued": queued}
        log.info("Cerebro %.1fs: %s", elapsed, decision)
        with open(self.data_dir / "brain.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
