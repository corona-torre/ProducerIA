"""Escaleta (stream rundown) by phases — timed only where timing makes sense.

Two formats:
- juego:   apertura → prejuego (podcast-style, timed) → gameplay (NOT timed: daily challenge
           + "comodines" released on moments: death, win, waiting, scare, silence) →
           postjuego (timed) → despedida. Moments are genre-agnostic (shooter, extraction,
           horror…); the genre comes from the game dossier.
- podcast: apertura → programa (timed blocks, one or more researched topics) → despedida.

The whole point is content: every block and comodín is meant to end up as a clip with a
strong hook in its first 3 seconds (plan["clips_objetivo"]).

Phases follow Morris' own scene changes (Starting / talk scenes / game scenes / Ended); Chayo
never changes scenes for this. Manual phase/block buttons exist too.
Chayo warns in the headset one minute before a timed block ends.
"""
import json
import logging
import random
import re
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

log = logging.getLogger("escaleta")

DAYS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
PHASES = {
    "juego": ["apertura", "prejuego", "gameplay", "postjuego", "despedida"],
    "podcast": ["apertura", "programa", "despedida"],
}
TIMED = {"prejuego", "postjuego", "programa"}
FREE = {"gameplay"}  # no clock: comodines only
GAME_SCENES = {"Play", "OnlyScreen"}
TALK_SCENES = {"FullFace", "Talking"}

# In-game moments that call for a comodín (any genre)
MOMENT = {
    "muerte": re.compile(r"me mataron|me mat[oó]|nos mat|me mor[ií]|\bmor[ií]\b|perd[ií]mos|"
                         r"perd[ií]\b|valió|ya vali|me tumbaron|me borraron|game over", re.I),
    "logro": re.compile(r"extraj|extracci[oó]n|sal[ií] vivo|ya sal[ií]|lo logr|ganamos|gan[eé]\b|"
                        r"pasamos|victoria|completamos|lo encontramos|lo cazamos", re.I),
    "espera": re.compile(r"lobby|cargando|esperando (la )?partida|buscando partida|matchmaking|"
                         r"pantalla de carga", re.I),
    "susto": re.compile(r"qu[eé] fue eso|me asust|me espant|est[aá] aqu[ií]|lo escuchaste|"
                        r"se apag[oó]|hay algo|me cag[oó] del susto", re.I),
}
# Plans generated before the genre-agnostic moments
ALIAS = {"extraccion": "logro", "lobby": "espera"}


# Voice: "Chayo, escaleta de Phasmophobia" / "Chayo, arma la escaleta de podcast sobre A, B y C".
# It must be an order ("<verb> la escaleta" or starting with "escaleta"), so "ponle en la
# escaleta" or a casual "hoy jugamos…" never replaces the plan.
VOICE_ORDER = re.compile(
    r"\b(?:arm|ármame|haz|hazme|prepar|gener|cambi|nueva)\w*\s+(?:\w+\s+){0,2}escaleta"
    r"|^\W*(?:\w+\W+)?escaleta\b", re.I)
VOICE_PODCAST = re.compile(r"escaleta\b.*?\bpod ?cast\w*\s+(?:de|sobre|acerca de|con|del)\s+(.+)", re.I)
VOICE_PERSONAL = re.compile(r"escaleta\b.*?\b(?:pl[aá]tica|personal|sin (?:tema|juego)s?|libre)\b", re.I)
VOICE_GAME = re.compile(r"escaleta\s+(?:de|del|para|con)\s+(?:hoy\s+)?(?:(?:el\s+)?juego\s+)?(.+)", re.I)
HOURS = re.compile(r"\s*,?\s*(?:de|por|para)\s+(\d+(?:[.,]5)?|una|dos|tres|cuatro|cinco|seis)\s+horas?\b", re.I)
WORD_HOURS = {"una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6}


def parse_voice(text: str) -> tuple[str, str | list[str] | None, float | None] | None:
    """(formato, juego | temas | None, horas) or None when it is not an escaleta order."""
    if not VOICE_ORDER.search(text):
        return None
    hours = None
    if m := HOURS.search(text):
        raw = m.group(1).lower()
        hours = WORD_HOURS.get(raw) or float(raw.replace(",", "."))
        text = text[:m.start()] + text[m.end():]
    if m := VOICE_PODCAST.search(text):
        parts = [p.strip(" .¿?¡!") for p in re.split(r"[,;]", m.group(1))]
        if len(parts) > 1 and " y " in parts[-1]:  # "A, B y C" -> A, B, C
            parts[-1:] = parts[-1].rsplit(" y ", 1)
        return "podcast", [p for p in parts if p], hours
    if VOICE_PERSONAL.search(text):  # "escaleta de plática / personal / sin tema"
        return "podcast", [], hours
    if m := VOICE_GAME.search(text):
        name = m.group(1).strip(" .¿?¡!")
        if name.lower() not in ("hoy", "ahora", "ahorita"):
            return "juego", name, hours
    return "juego", None, hours  # "arma la escaleta" = current (detected) game


def split_long(blocks: list[dict], max_min: int) -> list[dict]:
    """Models sometimes return a 130-min block; split it into parts of <= max_min minutes."""
    out = []
    for b in blocks:
        total = int(b.get("minutos") or 0)
        if total <= max_min:
            out.append(b)
            continue
        parts = -(-total // max_min)  # ceil
        base, extra = divmod(total, parts)
        for k in range(parts):
            part = {**b, "titulo": f"{b['titulo']} (parte {k + 1}/{parts})",
                    "minutos": base + (1 if k < extra else 0)}
            if k:  # the hook only works once
                part["gancho_3s"] = None
                part["dinamica"] = f"Continúa: profundiza, mete al chat, remata. {b.get('dinamica', '')}"
            out.append(part)
    return out


SUSPECT = re.compile(r"(?i)\b(?:el otro d[ií]a|ayer|la vez pasada|la otra vez|me pas[oó]|"
                     r"chayo (?:me )?(?:jur[oó]|vio|dijo que vio|encontr[oó]|detect[oó]|descubri[oó]|comprob[oó])|"
                     r"glitch|bug)\b")


TAG = re.compile(r"\s*\{\{\s*(m:\d+|exp|inv)\s*\}\}")
SENTENCE = re.compile(r"[^.!?…]*(?:\{\{[^}]*\}\}[^.!?…]*)*[.!?…]*\s*(?:\{\{[^}]*\}\})*")


def post_json(url: str, body: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


COMMON_RULES = """Chayo es la productora IA que solo oye Morris (si la usa, Morris dice "Dice la
Chayo que…", máximo 2-3 veces en TODA la escaleta: si se repite, cansa). Nada de bromas de autolesión ni insultos reales. NO uses frases trilladas de
ejemplos ("pásenle a lo barrido", "lo del OXXO", "¿ya estamos? sobres"). Todo fresco.
Ningún bloque dura más de 30 min (si un tema da para más, hazlo en bloques distintos con
ángulos distintos). No anuncies qué se jugará o platicará mañana: el gancho de cierre
promete algo sin nombrar juegos ni temas que no te dieron.

OBJETIVO REAL: generar clips extremadamente virales para TikTok/Shorts/Reels. Cada bloque y
cada comodín debe poder terminar en un clip: algo que Morris diga o haga que se entienda SIN
contexto, con un gancho fuerte en los PRIMEROS 3 SEGUNDOS (pregunta polémica, afirmación
exagerada, confesión, reto, dato increíble) y un remate. Escribe los ganchos tal como Morris
los diría en voz alta, cortos (máximo 12 palabras). Los ganchos pueden exagerar el TONO,
nunca los DATOS: precios, fechas y cifras salen tal cual de la investigación o del
expediente (no inventes números, ni de episodio).

NADA DE ESTEREOTIPOS "norteños" de postal: carne asada, asador, carbón, hielera, sombrero,
rancho, suegra, Infonavit, troca, etc. El humor sale de lo que pasa en el juego o en el tema
de hoy, no de clichés regionales. Si una broma necesita explicarse, no sirve.

RUNNING GAG = un chiste recurrente del día que Morris retoma 3-6 veces con variaciones.
Debe nacer de algo REAL de hoy (una mecánica, un enemigo, un objeto, una noticia del tema,
algo absurdo del juego) y entenderse en una frase por cualquier mexicano de 25 años.
Da: "idea" (una frase), "de_donde_sale" (qué cosa real del juego/tema lo inspira) y
"ejemplos" (3-4 frases cortas listas para decir en momentos distintos).

HONESTIDAD (lo más importante): NUNCA afirmes hechos que no estén en la memoria de Morris, el
expediente o la investigación que te doy. En concreto:
- Chayo NO juega, NO ve la pantalla, NO revisa el setup ni comprueba nada: jamás escribas que
  Chayo vio, juró, encontró, detectó o descubrió algo.
- Nada de "el otro día", "ayer", "la vez pasada", "me pasó que…" si ese suceso no está tal cual
  en la memoria.
- No inventes fallas, glitches, logros, compras, rachas ni resultados de Morris.
- Los guiones en voz de Morris usan preguntas, retos, planes de HOY e instrucciones; si hace
  falta una historia suya que no tienes, déjala como hueco: "[cuenta aquí tu peor partida]".

FUENTES OBLIGATORIAS: toda frase que AFIRME algo (sobre Morris, su pasado, sus gustos, el juego,
un tema, una cifra) termina con su etiqueta de fuente, pegada antes del punto:
  {{m:ID}} = un dato de la memoria de Morris (usa el ID exacto de la lista),
  {{exp}}  = del expediente del juego,   {{inv}} = de la investigación del tema.
Ejemplo: "Yo siempre me voy con los verdes {{m:17936450}}." Preguntas, retos, planes de hoy e
instrucciones NO llevan etiqueta. Una afirmación sin etiqueta válida se BORRA automáticamente,
así que si no tienes fuente, conviértela en pregunta."""


class Escaleta:
    def __init__(self, gemini_url: str, data_dir: Path, config_dir: Path, game_ctx, chayo,
                 listening_fn, scene_fn):
        self.gemini_url, self.game_ctx, self.chayo = gemini_url, game_ctx, chayo
        self.listening_fn, self.scene_fn = listening_fn, scene_fn
        self.memory = None  # set by main: what Chayo knows about Morris (personal dynamics)
        self.dir = data_dir / "escaletas"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.config_dir, self.data_dir = config_dir, data_dir
        self.plan: dict | None = None
        self.started_at: float | None = None
        self._was_listening = False
        self._silent_since: float | None = None
        self.generating = False
        self._live_seen = False  # this run has been on air (only then OBS stopping stops it)
        self.reset()
        self._load_today()
        self._state_file = data_dir / "escaleta_state.json"
        self._restore_state()
        threading.Thread(target=self._loop, daemon=True).start()

    # --- survive controller restarts (a restart mid-stream sent it back to "apertura") ---
    STATE_KEYS = ("phase", "block", "started_at", "block_started", "played", "last_scene",
                  "_live_seen", "warned")

    def _save_state(self):
        try:
            data = {k: getattr(self, k) for k in self.STATE_KEYS}
            data["used_comodines"] = sorted(self.used_comodines)
            data["fecha"] = (self.plan or {}).get("fecha")
            self._state_file.write_text(json.dumps(data), encoding="utf-8")
        except Exception as e:
            log.warning("No se pudo guardar el estado de la escaleta: %s", e)

    def _restore_state(self):
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
        except Exception:
            return
        if (not self.plan or not data.get("started_at") or data.get("fecha") != self.plan.get("fecha")
                or time.time() - data["started_at"] > 12 * 3600 or data.get("phase") not in self.phases):
            return
        for k in self.STATE_KEYS:
            setattr(self, k, data.get(k))
        self.warned = tuple(self.warned) if self.warned else None
        self.used_comodines = set(data.get("used_comodines") or [])
        self._was_listening = True  # already on air: no new "going live" start
        log.info("Escaleta restaurada en %s (bloque %s)", self.phase, self.block)

    def reset(self):
        self.phase = "apertura"
        self.block = 0
        self.block_started: float | None = None
        self.warned: tuple | None = None
        self.played = False  # gameplay already happened (talk scenes now mean postjuego)
        self.last_scene: str | None = None
        self.last_comodin = 0.0
        self.used_comodines: set[int] = set()

    @property
    def formato(self) -> str:
        return (self.plan or {}).get("formato", "juego")

    @property
    def phases(self) -> list[str]:
        return PHASES[self.formato]

    # --- generation ---
    def generate(self, hours: float = 4, formato: str = "juego", juego: str | None = None,
                 temas: list[str] | None = None) -> dict:
        if formato not in PHASES:
            raise ValueError(f"Formato desconocido: {formato}")
        now = datetime.now()
        analysis = self.data_dir / "research" / "analisis_elmariana.md"
        techniques = ""
        if analysis.exists():  # only techniques/don'ts: the sample rundown got copied verbatim
            m = re.search(r"## d\).*", analysis.read_text(encoding="utf-8"), re.S)
            techniques = re.sub(r"(?i)tafil", "", m.group(0) if m else "")[:3500]
        segments = (self.config_dir / "segmentos.yaml").read_text(encoding="utf-8")
        header = f"""Eres productor/a de streams. Arma la escaleta de HOY para MrMorrisGamer:
streamer mexicano del norte (habla natural, sin decir de dónde es), audiencia 20-36 años y MUY
pequeña: el objetivo es retener a cada persona que entra y sacar clips virales.
Día: {DAYS[now.weekday()]} {now:%d/%m/%Y}. Transmisión de unas {hours:g} horas (empieza ~6 pm).

Segmentos recurrentes (úsalos SOLO si encajan con lo de hoy; adapta nombre y mecánica al
género o al tema, y no fuerces los que son de otro tipo de juego):
{segments}

Técnicas del análisis de formato (aplícalas sin copiar frases de nadie):
{techniques}

{COMMON_RULES}

{self._personal_section()}
"""
        if formato == "juego":
            game, research = self._prepare_game(juego), None
            prompt = header + self._game_prompt(game)
        else:
            temas = [t.strip() for t in (temas or []) if t.strip()]
            # No topics = "no sé de qué hablar hoy": a personal talk built from the dynamics
            game, research = None, self._research_topics(temas) if temas else []
            prompt = header + self._podcast_prompt(research)

        plan = json.loads(post_json(f"{self.gemini_url}/generate",
                                    {"prompt": prompt, "json_output": True}, 240)["text"])
        facts = "\n".join(f"- {r.get('tema')}: {str(r.get('resumen') or r)[:600]}" for r in research or [])
        if game:
            facts += "\n" + (self.game_ctx.dossier or "")[:3000]
        if research:
            plan["investigacion"] = research
        elif game:
            plan["expediente"] = self.game_ctx.dossier
        plan = self.enforce_sources(self.verify(plan, facts))
        for ph in TIMED:
            if ph in PHASES[formato]:
                plan[ph] = split_long(plan.get(ph) or [], 30)
        for c in self._comodines(plan):
            c["cuando"] = ALIAS.get(c.get("cuando"), c.get("cuando"))
        plan.update(fecha=now.strftime("%Y-%m-%d"), formato=formato, juego=game, horas=hours)
        if research:
            plan["investigacion"] = research
        elif game:
            plan["expediente"] = self.game_ctx.dossier
        slug = re.sub(r"[^a-z0-9]+", "-", (game or ("podcast" if research else "platica")).lower()).strip("-")[:30]
        body = json.dumps(plan, ensure_ascii=False, indent=2)
        (self.dir / f"{plan['fecha']}.json").write_text(body, encoding="utf-8")  # today's active one
        (self.dir / f"{plan['fecha']}_{slug}_{now:%H%M}.json").write_text(body, encoding="utf-8")
        self.plan = plan
        self.stop()
        log.info("Escaleta (%s) generada: %s", formato, plan.get("titulo_stream"))
        return plan

    def _memory_ids(self, limit: int) -> str:
        mem = getattr(self, "memory", None)
        items = mem.items() if mem else []
        if len(items) > limit:  # newest half + random half
            half = limit // 2
            items = items[-half:] + random.sample(items[:-half], limit - half)
        return "\n".join(f"- [m:{i['id']}] ({i['tipo']}) {i['texto']}" for i in items)

    def enforce_sources(self, plan: dict) -> dict:
        """Hard rule, in code: a sentence with a source tag must point to something that exists;
        a tagged sentence with a bad source is deleted. Tags are stripped from what Morris reads
        and recorded in plan["fuentes"] (frase -> fuente) so every claim can be traced."""
        mem = getattr(self, "memory", None)
        ids = {str(i["id"]): i["texto"] for i in (mem.items() if mem else [])}
        has = {"exp": bool(plan.get("expediente")), "inv": bool(plan.get("investigacion"))}
        fuentes, removed = [], []

        def clean(text: str) -> str:
            out = []
            for sent in SENTENCE.findall(text):
                tags = TAG.findall(sent)
                body = TAG.sub("", sent).strip()
                if not tags:
                    out.append(body)
                    continue
                ok = []
                for t in tags:
                    if t.startswith("m:") and t[2:] in ids:
                        ok.append("memoria: " + ids[t[2:]])
                    elif t in has and has[t]:
                        ok.append("expediente del juego" if t == "exp" else "investigación del tema")
                if ok:
                    out.append(body)
                    if len(body) > 12 and not body.endswith(":"):  # skip "base: memoria:" labels
                        fuentes.append({"frase": body, "fuente": " | ".join(ok)})
                else:
                    removed.append(body)
            return " ".join(x for x in out if x)

        def walk(node):
            if isinstance(node, str):
                return clean(node) if "{{" in node else node
            if isinstance(node, list):
                return [walk(x) for x in node]
            if isinstance(node, dict):
                return {k: (v if k in ("expediente", "investigacion", "fuentes", "verificacion") else walk(v))
                        for k, v in node.items()}
            return node
        plan = walk(plan)
        plan["fuentes"] = fuentes
        if removed:
            plan.setdefault("verificacion", []).extend(f"BORRADA (fuente inexistente): {r}" for r in removed)
        return plan

    def verify(self, plan: dict, facts: str = "") -> dict:
        """Second pass: rewrite any claim not backed by memory/dossier/research (invented
        anecdotes, things Chayo "saw"). Keeps the plan if the check fails."""
        flag = SUSPECT.findall(json.dumps(plan, ensure_ascii=False))
        mem = getattr(self, "memory", None)
        known = "\n".join(f"- [m:{i['id']}] {i['texto']}" for i in mem.items()) if mem else ""
        plan = {k: v for k, v in plan.items() if k != "verificacion"}
        prompt = f"""Eres verificador de hechos de una escaleta de stream. Busca SOLO las frases que afirman
hechos sin respaldo y propone su reemplazo. No reescribas nada más.

Hechos permitidos (lo único que se puede afirmar como pasado o real):
MEMORIA DE MORRIS (dicho por él en streams):
{known or "(vacía)"}
EXPEDIENTE / INVESTIGACIÓN:
{facts or "(nada)"}

Reglas:
- Chayo es una IA de voz: no juega, no ve pantalla, no revisa nada. Cualquier frase donde Chayo
  vio, juró, encontró, detectó, comprobó o "dice que" algo pasa/está (el setup, el juego, el
  chat) → quita a Chayo de esa frase por completo (no la suavices).
- Un tema de debate o una opinión para discutir ("¿dormir con ruido blanco es de psicópatas?")
  NO es un hecho: déjalo. Nunca cambies un tema por otro dato de la memoria.
- Sucesos pasados de Morris ("el otro día", "ayer", "me pasó", "perdí", "gané") que NO estén en
  la memoria → conviértelos en pregunta, plan o hueco "[cuenta aquí …]".
- Fallas, glitches, cifras, logros o datos del juego que no estén en los hechos → quítalos.
- Afirmaciones sobre el estado de HOY que nadie puede saber ("hoy el setup anda raro", "hoy me
  siento…", "hoy el juego está roto") → conviértelas en pregunta o quítalas.
- Las afirmaciones llevan etiqueta {{{{m:ID}}}}, {{{{exp}}}} o {{{{inv}}}}. Si una afirmación NO tiene
  etiqueta, o su etiqueta no dice lo mismo que la frase, conviértela en pregunta o hueco
  (sin etiqueta). Si sí coincide, déjala tal cual (con su etiqueta).
- No toques lo que es opinión, pregunta, reto, plan o broma claramente ficticia.
{("Palabras sospechosas detectadas: " + ", ".join(sorted(set(flag)))) if flag else ""}

Responde SOLO JSON: {{"cambios": [{{"antes": "fragmento EXACTO copiado de la escaleta (lo más corto
posible)", "despues": "reemplazo", "motivo": "corto"}}]}}  (lista vacía si todo está bien)

ESCALETA:
{json.dumps(plan, ensure_ascii=False)}"""
        notes = []
        try:
            out = json.loads(post_json(f"{self.gemini_url}/generate",
                                       {"prompt": prompt, "json_output": True}, 240)["text"])

            def fix(node, a, b):  # exact substring replacement inside string values only
                if isinstance(node, str):
                    return node.replace(a, b)
                if isinstance(node, list):
                    return [fix(x, a, b) for x in node]
                if isinstance(node, dict):
                    return {k: fix(v, a, b) for k, v in node.items()}
                return node
            for c in (out.get("cambios") or []) if isinstance(out, dict) else []:
                a, b = str(c.get("antes") or ""), str(c.get("despues") or "")
                if len(a) >= 6 and a in json.dumps(plan, ensure_ascii=False):
                    plan = fix(plan, a, b)
                    notes.append(TAG.sub("", f"{a} → {b} ({c.get('motivo', '')})"))
            log.info("Verificación: %d cambios", len(notes))
            plan["verificada"] = True
        except Exception as e:
            plan["verificada"] = False
            log.warning("Verificación falló: %s", e)
            if flag:
                notes = ["(no se pudo verificar: revisa frases con " + ", ".join(sorted(set(flag))) + ")"]
        plan["verificacion"] = notes
        return plan

    def voice_command(self, text: str) -> str | None:
        """Spoken escaleta request. Generates in the background; returns Chayo's ack."""
        cmd = parse_voice(text)
        if not cmd:
            return None
        if self.generating:
            return self.chayo.line("escaleta_ocupada", "Ya estoy armando una, espérame tantito.")
        formato, what, hours = cmd
        hours = hours or (self.plan or {}).get("horas") or 4

        def run():
            self.generating = True
            try:
                plan = self.generate(hours, formato,
                                     what if formato == "juego" else None,
                                     what if formato == "podcast" else None)
                self.chayo.say(self.chayo.line("escaleta_lista", "Lista la escaleta: {titulo}",
                                               titulo=plan.get("titulo_stream", "")))
                if self.listening_fn():  # already on air: go
                    self.start()
            except Exception as e:
                log.warning("Escaleta por voz falló: %s", e)
                self.chayo.say(self.chayo.line("escaleta_error", "No pude armar la escaleta, hazla en la página."))
            finally:
                self.generating = False
        threading.Thread(target=run, daemon=True).start()
        if formato == "podcast":
            return self.chayo.line("escaleta_armando_podcast", "Va, investigo {n} y armo el podcast. "
                                  "Dame un minuto.", n=f"{len(what)} tema" + ("s" if len(what) > 1 else ""))
        return self.chayo.line("escaleta_armando_juego", "Va, armo la escaleta de {juego}. Dame un minuto.",
                              juego=what or "este juego")

    def _prepare_game(self, juego: str | None) -> str:
        """The game of the day with its dossier researched (genre drives comodines and retos)."""
        if juego:
            self.game_ctx.prepare(juego)
        elif self.game_ctx.game and not self.game_ctx.dossier:
            self.game_ctx.prepare(self.game_ctx.game)
        return self.game_ctx.game or "por definir"

    def _research_topics(self, temas: list[str]) -> list[dict]:
        def one(tema):
            try:
                return {"tema": tema, "resumen": post_json(
                    f"{self.gemini_url}/research", {"topic": tema, "kind": "tema"}, 150)["summary"]}
            except Exception as e:
                log.warning("No se pudo investigar el tema '%s': %s", tema, e)
                return {"tema": tema, "resumen": ""}
        with ThreadPoolExecutor(max_workers=4) as pool:
            return list(pool.map(one, temas))

    def _game_prompt(self, game: str) -> str:
        return f"""FORMATO: VIDEOJUEGO. Juego: {game}. Expediente investigado del juego:
{self.game_ctx.dossier[:1800] or "(sin expediente)"}

Deduce el GÉNERO del juego (terror, shooter, extracción, supervivencia, deportes, etc.) y
haz TODO a la medida de ese género: reto, comodines, ganchos y bloques. Un juego de terror
vive de sustos, tensión y reacciones; un shooter de jugadas y piques; adapta.

ESTRUCTURA POR FASES:
- apertura: 1-3 min, gancho de 60 s.
- prejuego: tipo podcast ANTES de jugar, 15-30 min en bloques con minutos.
- gameplay: SIN tiempos ni jugadas planeadas (el juego manda). Solo: un reto del día y
  10-14 "comodines" = frases/acciones cortas listas para soltar en un momento del juego.
  "cuando" es uno de: "muerte" (pierde/muere), "logro" (gana, extrae, cumple objetivo),
  "espera" (lobby, cargando, entre partidas), "susto" (tensión, sorpresa, algo inesperado),
  "silencio" (lleva rato callado). Reparte según el género (terror: muchos de "susto").
- postjuego: tipo podcast DESPUÉS de jugar, 10-30 min en bloques con minutos.
- despedida: 5-15 min, con gancho para mañana.

Responde SOLO JSON:
{{"titulo_stream": "...", "gancho_apertura": "guion 60 s en voz de Morris: pregunta/reto/plan de hoy + solo hechos con fuente",
  "running_gag": {{"idea": "...", "de_donde_sale": "...", "ejemplos": ["..."]}}, "genero": "...",
  "apertura": {{"minutos": 2, "dinamica": "...", "indicaciones": ["..."]}},
  "prejuego": [{{"titulo": "...", "segmento": "nombre o null", "minutos": 10,
                 "gancho_3s": "...", "dinamica": "...", "indicaciones": ["..."],
                 "aviso_chayo": "corto"}}],
  "gameplay": {{"reto_del_dia": "...", "comodines": [{{"cuando": "muerte|logro|espera|susto|silencio",
                "idea": "frase/acción concreta", "segmento": "nombre o null"}}]}},
  "postjuego": [{{"titulo": "...", "segmento": "...", "minutos": 10, "gancho_3s": "...",
                  "dinamica": "...", "indicaciones": ["..."], "aviso_chayo": "corto"}}],
  "despedida": {{"minutos": 10, "dinamica": "...", "gancho_cierre": "..."}},
  "dinamicas": [{{"nombre": "del catálogo", "cuando": "platica|gameplay", "gancho_3s": "...",
                  "como": "cómo la hace hoy, concreto", "base": "memoria: … | pregunta abierta"}}],
  "clips_objetivo": [{{"fase": "prejuego|gameplay|postjuego|...", "idea": "qué tiene que pasar",
                       "gancho_3s": "primeras palabras del clip", "por_que": "por qué se comparte"}}]}}
clips_objetivo: 6-8."""

    def _personal_section(self) -> str:
        """Catalog of personal dynamics + what Chayo knows about Morris (from past streams)."""
        try:
            catalog = (self.config_dir / "dinamicas.yaml").read_text(encoding="utf-8")
        except OSError:
            catalog = ""
        known = self._memory_ids(24)
        return f"""DINÁMICAS PERSONALES (para que Morris nunca se quede sin qué decir ni juegue en
silencio; el contenido más compartible es lo PERSONAL, no las noticias). Catálogo:
{catalog}
Lo que sabemos de Morris por streams anteriores (REAL, dicho por él; cita el ID como {{{{m:ID}}}}):
{known or "(todavía nada: plantea las dinámicas como preguntas para que él cuente lo suyo)"}

Elige 5-8 dinámicas variadas que encajen con hoy y personalízalas: si hay un dato real de la
memoria que sirva, úsalo ("base": "memoria: …"); si no, plantéala como pregunta abierta para que
Morris cuente lo suyo ("Cuenta la peor vez que te trolearon") y "base": "pregunta abierta".
NUNCA inventes anécdotas, gustos ni datos de su vida (ni su edad, ni lo que hizo "el otro
día" si no está en la memoria). Úsalas como bloques de plática
("segmento" = nombre de la dinámica) y en la lista "dinamicas" (las de gameplay se sueltan
mientras juega)."""

    def _podcast_prompt(self, research: list[dict]) -> str:
        if not research:
            return """FORMATO: PLÁTICA PERSONAL (hoy NO hay juego ni temas: Morris no sabe de qué hablar).
El programa se arma con las DINÁMICAS PERSONALES de arriba + el chat: cada bloque es una
dinámica distinta (o dos cortas), con su gancho de 3 s, indicaciones concretas de cómo
contarla y preguntas para el chat. Nada de noticias ni farándula.

ESTRUCTURA POR FASES:
- apertura: 1-3 min, gancho de 60 s (una confesión o una pregunta que enganche).
- programa: bloques de 10-25 min; la mejor dinámica NO al final: adelántala y deja una
  "promesa" para después.
- despedida: 5-15 min.
- La suma de minutos de apertura + programa + despedida debe dar las horas de hoy.
También 8-10 "comodines" con "cuando": "silencio" o "chat", frases listas para soltar.

Responde SOLO JSON:
{"titulo_stream": "...", "gancho_apertura": "guion 60 s en voz de Morris: pregunta/reto/plan de hoy + solo hechos con fuente",
  "running_gag": {"idea": "...", "de_donde_sale": "...", "ejemplos": ["..."]},
  "apertura": {"minutos": 2, "dinamica": "...", "indicaciones": ["..."]},
  "programa": [{"titulo": "...", "tema": "nombre de la dinámica", "segmento": "nombre de la dinámica",
                 "minutos": 15, "gancho_3s": "...", "dinamica": "...",
                 "indicaciones": ["cómo contarla…"], "postura": "...",
                 "preguntas_chat": ["..."], "aviso_chayo": "corto"}],
  "comodines": [{"cuando": "silencio|chat", "idea": "..."}],
  "despedida": {"minutos": 10, "dinamica": "...", "gancho_cierre": "..."},
  "dinamicas": [{"nombre": "del catálogo", "cuando": "platica", "gancho_3s": "...",
                  "como": "cómo la hace hoy, concreto", "base": "memoria: … | pregunta abierta"}],
  "clips_objetivo": [{"fase": "programa|apertura|despedida", "idea": "qué tiene que pasar",
                       "gancho_3s": "primeras palabras del clip", "por_que": "por qué se comparte"}]}
clips_objetivo: 6-8."""
        notes = "\n\n".join(f"### {r['tema']}\n{r['resumen'][:2200] or '(sin investigación)'}"
                            for r in research)
        return f"""FORMATO: PODCAST (hoy NO hay juego; Morris platica a cámara).
Temas de hoy con su investigación (usa estos datos, no inventes cifras ni fechas):
{notes}
Mezcla los temas con 1-2 dinámicas personales para que no suene a noticiero.

ESTRUCTURA POR FASES:
- apertura: 1-3 min, gancho de 60 s que mencione el tema más fuerte.
- programa: bloques con minutos (15-30 cada uno) que cubran TODOS los temas, ordenados para
  retener (el tema más fuerte NO va al final completo: adelántalo y deja una "promesa" para
  después). Cada bloque: gancho de 3 s, dinámica, indicaciones con DATOS concretos de la
  investigación, una postura de Morris para debatir, y preguntas para el chat.
- despedida: 5-15 min, con gancho para el siguiente programa.
- La suma de minutos de apertura + programa + despedida debe dar las horas de hoy (si los
  temas no alcanzan, agrega bloques con otros ángulos de los mismos temas, debate con el
  chat o un segmento recurrente que encaje).
También 8-10 "comodines" con "cuando": "silencio" (para revivir la plática) o "chat"
(para meter a la raza), frases listas para soltar.

Responde SOLO JSON:
{{"titulo_stream": "...", "gancho_apertura": "guion 60 s en voz de Morris: pregunta/reto/plan de hoy + solo hechos con fuente",
  "running_gag": {{"idea": "...", "de_donde_sale": "...", "ejemplos": ["..."]}},
  "apertura": {{"minutos": 2, "dinamica": "...", "indicaciones": ["..."]}},
  "programa": [{{"titulo": "...", "tema": "uno de los temas", "segmento": "nombre o null",
                 "minutos": 20, "gancho_3s": "...", "dinamica": "...",
                 "indicaciones": ["dato concreto…"], "postura": "...",
                 "preguntas_chat": ["..."], "aviso_chayo": "corto"}}],
  "comodines": [{{"cuando": "silencio|chat", "idea": "..."}}],
  "despedida": {{"minutos": 10, "dinamica": "...", "gancho_cierre": "..."}},
  "dinamicas": [{{"nombre": "del catálogo", "cuando": "platica", "gancho_3s": "...",
                  "como": "cómo la hace hoy, concreto", "base": "memoria: … | pregunta abierta"}}],
  "clips_objetivo": [{{"fase": "programa|apertura|despedida", "idea": "qué tiene que pasar",
                       "gancho_3s": "primeras palabras del clip", "por_que": "por qué se comparte"}}]}}
clips_objetivo: 6-8."""

    def saved(self) -> list[dict]:
        out = []
        for f in sorted(self.dir.glob("*_*.json"), reverse=True)[:30]:
            try:
                p = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            out.append({"archivo": f.stem, "titulo": p.get("titulo_stream"),
                        "formato": p.get("formato", "juego"), "juego": p.get("juego")})
        return out

    def load(self, name: str):
        """Use a saved escaleta as today's (e.g. one prepared earlier)."""
        path = self.dir / f"{Path(name).name}.json"
        if not path.exists():
            raise ValueError(f"No existe: {name}")
        plan = json.loads(path.read_text(encoding="utf-8"))
        for c in self._comodines(plan):
            c["cuando"] = ALIAS.get(c.get("cuando"), c.get("cuando"))
        plan["fecha"] = f"{datetime.now():%Y-%m-%d}"  # chosen for today
        (self.dir / f"{datetime.now():%Y-%m-%d}.json").write_text(
            json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
        self.plan = plan
        self.stop()
        if plan.get("formato", "juego") == "juego" and plan.get("juego") not in (None, "por definir"):
            self.game_ctx.set_game(plan["juego"])

    def _load_today(self):
        path = self.dir / f"{datetime.now():%Y-%m-%d}.json"
        if path.exists():
            plan = json.loads(path.read_text(encoding="utf-8"))
            if "gameplay" in plan or plan.get("formato") == "podcast":  # skip the old time-only format
                for c in self._comodines(plan):
                    c["cuando"] = ALIAS.get(c.get("cuando"), c.get("cuando"))
                self.plan = plan

    # --- phase helpers ---
    @staticmethod
    def _comodines(plan: dict | None) -> list[dict]:
        plan = plan or {}
        if plan.get("formato") == "podcast":
            return plan.get("comodines") or []
        return (plan.get("gameplay") or {}).get("comodines") or []

    def _blocks(self) -> list[dict]:
        p = self.plan or {}
        if self.phase in TIMED:
            return p.get(self.phase) or []
        if self.phase in ("apertura", "despedida"):
            item = p.get(self.phase)
            return [{"titulo": self.phase.capitalize(), **item}] if item else []
        return []  # gameplay is not timed

    def set_phase(self, phase: str, announce: bool = True):
        if phase not in self.phases or not self.plan:
            return
        if phase == "gameplay":
            self.played = True
        self.phase, self.block, self.block_started, self.warned = phase, 0, time.time(), None
        log.info("Fase: %s", phase)
        if announce:
            self._announce()

    def move(self, step: int):
        """Next/previous block; past the last block of a phase goes to the next phase."""
        if not self.plan:
            return
        blocks = self._blocks()
        nb = self.block + step
        if 0 <= nb < len(blocks):
            self.block, self.block_started, self.warned = nb, time.time(), None
            self._announce()
            return
        i = self.phases.index(self.phase) + (1 if step > 0 else -1)
        if 0 <= i < len(self.phases):
            self.set_phase(self.phases[i])

    def start(self):
        if not self.plan:
            raise ValueError("No hay escaleta de hoy; genérala primero")
        self.reset()
        self._live_seen = False
        self.started_at = time.time()
        self.set_phase("apertura")

    def stop(self):
        """Back to 'not started'; the clocks stop (the plan stays)."""
        self.started_at = None
        self._live_seen = False
        self.reset()

    def _say(self, instruction: str):
        if self.started_at and self.chayo.can_reply and self.listening_fn():
            self.chayo.reply(instruction)

    def _announce(self):
        if self.phase == "gameplay":
            reto = (self.plan.get("gameplay") or {}).get("reto_del_dia", "")
            self._say(f"Empieza el gameplay. Recuérdale a Morris en una frase el reto del día: {reto}")
            return
        blocks = self._blocks()
        if blocks:
            b = blocks[self.block]
            hook = f" Que arranque con este gancho: \"{b['gancho_3s']}\"." if b.get("gancho_3s") else ""
            self._say(f"Empieza '{b['titulo']}'. Dile a Morris corto y con energía: "
                      f"{b.get('aviso_chayo') or b.get('dinamica', '')}.{hook}")

    # --- live ---
    def on_heard(self, text: str):
        """During gameplay, a death/win/waiting/scare moment releases a matching comodín."""
        if self.phase != "gameplay" or not self.plan or time.time() - self.last_comodin < 90:
            return
        for moment, rx in MOMENT.items():
            if rx.search(text):
                self.comodin(moment)
                return

    def silence_comodin(self) -> bool:
        """Energy push hook: during free-form phases a silence gets one of today's comodines."""
        return self.phase in FREE | {"programa"} and bool(self.comodin("silencio"))

    def comodin(self, moment: str) -> dict | None:
        moment = ALIAS.get(moment, moment)
        options = [(i, c) for i, c in enumerate(self._comodines(self.plan))
                   if c.get("cuando") == moment and i not in self.used_comodines]
        if not options:
            return None
        i, c = options[0]
        self.used_comodines.add(i)
        self.last_comodin = time.time()
        self._say(f"Momento de {moment}. Pásale a Morris esta idea, corta y con chispa: {c['idea']}")
        return c

    def _loop(self):
        while True:
            time.sleep(3)
            try:
                self._tick()
            except Exception as e:
                log.warning("Escaleta: %s", e)
            self._save_state()

    def _tick(self):
        listening = self.listening_fn()
        # Auto start when OBS starts streaming/recording (edge only: a manual stop sticks),
        # auto stop two minutes after it ends (the clock used to run forever).
        going_live = listening and not self._was_listening and self.started_at is None
        self._was_listening = listening
        if going_live:
            if self.plan and self.plan.get("fecha") != f"{datetime.now():%Y-%m-%d}":
                self.plan = None  # yesterday's escaleta is not today's show
                self._load_today()
            if self.plan:
                self.start()
            elif self.chayo.can_reply and not self.generating:
                self.chayo.reply(
                    "Avísale a Morris en una frase que hoy no hay escaleta y que si quiere te "
                    "diga 'Chayo, escaleta de' y el juego, o 'Chayo, escaleta de podcast sobre' "
                    "y los temas.")
        if not self.plan:
            return
        if self.started_at is None:
            return
        if not listening:
            if not self._live_seen:  # started by hand before going live (rehearsal): keep going
                return
            self._silent_since = self._silent_since or time.time()
            if time.time() - self._silent_since > 120:
                log.info("OBS ya no transmite ni graba: escaleta detenida")
                self.stop()
            return
        self._silent_since, self._live_seen = None, True
        self._follow_scene()
        blocks = self._blocks()
        if not blocks or self.block_started is None:
            return
        b = blocks[self.block]
        remaining = b.get("minutos", 0) * 60 - (time.time() - self.block_started)
        key = (self.phase, self.block)
        if remaining <= 60 and self.warned != key:
            self.warned = key
            nxt = blocks[self.block + 1] if self.block + 1 < len(blocks) else None
            if nxt:
                self._say(f"Avísale a Morris en una frase que en un minuto toca '{nxt['titulo']}': "
                          f"{nxt.get('dinamica', '')}")
            elif self.phase == "prejuego":
                self._say("Avísale a Morris en una frase que ya va siendo hora de entrarle al juego.")
            elif self.phase in ("postjuego", "programa"):
                self._say("Avísale a Morris en una frase que ya va siendo hora de despedirse.")
        if remaining <= 0 and self.block + 1 < len(blocks):
            self.block, self.block_started = self.block + 1, time.time()

    def _follow_scene(self):
        """Morris' scene changes drive the phases (never the other way around)."""
        scene = self.scene_fn()
        if not scene or scene == self.last_scene:
            return
        self.last_scene = scene
        target = None
        if scene == "Starting":
            target = "apertura"
        elif scene == "Ended":
            target = "despedida"
        elif self.formato == "podcast" and scene in GAME_SCENES | TALK_SCENES:
            target = "programa"
        elif scene in GAME_SCENES:
            target = "gameplay"
        elif scene in TALK_SCENES:
            target = "postjuego" if self.played else "prejuego"
        if target and target != self.phase:
            self.set_phase(target)

    def current(self) -> dict:
        """Where the show is right now (goes into each clip of the log)."""
        if not self.plan or self.started_at is None:
            return {}
        blocks = self._blocks()
        b = blocks[self.block] if self.block < len(blocks) else {}
        return {"fase": self.phase, "bloque": b.get("titulo")}

    def state(self) -> dict:
        now = datetime.now()
        today = f"{DAYS[now.weekday()]} {now:%d/%m/%Y}"
        if not self.plan:
            return {"plan": None, "hoy": today}
        blocks = self._blocks()
        remaining = None
        if blocks and self.block_started and self.started_at:
            remaining = max(0, int(blocks[self.block].get("minutos", 0) * 60
                                   - (time.time() - self.block_started)))
        running = self.started_at is not None
        return {"plan": self.plan, "hoy": today, "formato": self.formato, "phases": self.phases,
                "phase": self.phase, "block": self.block, "started": running,
                "remaining_s": remaining,
                "phase_elapsed_s": int(time.time() - self.block_started)
                if running and self.block_started else 0,
                "elapsed_s": int(time.time() - self.started_at) if running else 0,
                "used_comodines": sorted(self.used_comodines)}
