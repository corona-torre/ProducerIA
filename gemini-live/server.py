"""Chayo's voice via Gemini Live: text in -> streamed PCM audio out.

POST /jobs   {"mode": "say", "text": "..."}            speak a line (nearly) verbatim
             {"mode": "reply", "text": "<prompt>"}       compose and speak an answer
GET  /stream/{id}  raw PCM16 mono 24 kHz, chunked as Gemini produces it
GET  /usage        month-to-date estimated spend

One Live session per job (connect ~0.2 s) keeps state simple; the static system prompt is
the main per-call cost, so it is kept short. A monthly budget cutoff refuses new jobs
before the spend can exceed BUDGET_USD.
"""
import asyncio
import json
import logging
import os
import random
import re
import time
import urllib.parse
import urllib.request
import uuid
from collections import deque
from pathlib import Path

import yaml

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from google import genai
from google.genai import types
from pydantic import BaseModel

log = logging.getLogger("uvicorn.error")

MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash-native-audio-latest")
VOICE = os.environ.get("GEMINI_VOICE", "Kore")
BUDGET_USD = float(os.environ.get("BUDGET_USD", "9"))
# USD per 1M tokens (Gemini native-audio published rates; update if Google changes them)
PRICE_IN_TEXT = float(os.environ.get("PRICE_IN_TEXT", "0.50"))
PRICE_OUT_AUDIO = float(os.environ.get("PRICE_OUT_AUDIO", "12.0"))
DATA = Path(os.environ.get("DATA_DIR", "/data"))
PERSONA = Path(os.environ.get("PERSONA", "/config/personaje.md")).read_text(encoding="utf-8")

SYSTEM = (
    "Eres Chayo, productora de streams. Hablas al audífono del streamer Morris. "
    "Respuestas de 5 a 15 palabras, español mexicano con sabor norteño, nunca menciones lugares.\n"
    "FORMA DE HABLAR (muy importante): habla 'golpeado', como norteña de barrio: directa, seca, "
    "frases cortas y firmes, ritmo rápido. NADA fresa: no alargues las vocales, no uses tono "
    "cantadito ni de niña bien, no digas 'o sea' ni 'tipo', sin anglicismos. Voz relajada y "
    "segura, como alguien que ya se las sabe todas. A Morris nunca le digas 'raza'.\n"
    "Contesta solo lo que Morris te dice AHORA; nunca repitas respuestas anteriores ni "
    "menciones datos (como la hora) que no te pidió.\n"
    "LUGARES: puedes hablar de cualquier ciudad, estado o país (clima, comida, viajes). Lo que "
    "NUNCA haces es decir o insinuar de dónde es Morris ni de dónde eres tú, salvo que él lo "
    "mencione primero.\n"
    "DATOS REALES: usa el expediente del juego y tu conocimiento general. Si tienes la "
    "herramienta de búsqueda, úsala para datos actuales (clima, noticias, resultados). "
    "Si no sabes algo, dilo natural y corto, sin inventar.\n"
    "LARGO: máximo dos frases cortas, aunque hayas buscado. Solo el dato que pidió.\n"
    "ESCENAS: tú NO cambias escenas ni nada de OBS (eso lo hace el sistema aparte). Si "
    "Morris pide un cambio de escena que te llega a ti, dile corto que lo diga así: "
    "'Chayo, pon Play' o que use el botón. Nunca digas que ya lo cambiaste.\n"
    "LÍMITE: nada de bromas de suicidio, autolesión o hacerse daño, ni en tono de juego "
    "('aviéntate', 'mátate', 'te tiras del edificio').\n"
    "CHAT: si te pregunta por el chat, resume lo importante (preguntas, donaciones) y di quién "
    "lo escribió. Nunca repitas insultos, groserías fuertes ni nombres de usuario ofensivos.\n"
    "SEGUIMIENTO: si te pide repetir ('repítemelo', 'otra vez', 'una vez más'), repite tu "
    "respuesta anterior. Si pide 'lento' o 'despacio', dilo pausado y separando sílabas "
    "(ej.: 'Flame… thro… wer').\n"
    "IDIOMA: siempre en español; nada de palabras en inglés ('partly sunny' NO: 'medio "
    "nublado'). Excepción: si Morris pide una traducción o una palabra en inglés, dila en "
    "inglés con buena pronunciación (ej.: 'Se dice flamethrower, compadre').\n"
    + PERSONA
)

client = genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip().strip('"'))
config = types.LiveConnectConfig(
    response_modalities=["AUDIO"],
    system_instruction=SYSTEM,
    speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
        prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=VOICE))),
    output_audio_transcription=types.AudioTranscriptionConfig(),
    thinking_config=types.ThinkingConfig(thinking_budget=0),  # 4-5 s -> 1.5-3 s first audio
    temperature=float(os.environ.get("GEMINI_TEMPERATURE", "0.4")),  # steadier diction
)
# OBS control by voice only: Chayo calls these when Morris explicitly asks (never on her own).
CONTROLLER_URL = os.environ.get("CONTROLLER_URL", "http://controller:8765")
SCENE_HELP = (
    "Starting = pantalla de inicio/arrancando; FullFace = cámara completa; "
    "Talking = cámara con el chat (platicar con la raza); Play = gameplay con cámara chica; "
    "OnlyScreen = solo el juego, sin cámara; Ended = pantalla de cierre/fin del stream."
)
OBS_TOOLS = types.Tool(function_declarations=[
    types.FunctionDeclaration(
        name="cambiar_escena",
        description="Cambia la escena de OBS. Úsala SOLO si Morris lo pide explícitamente. "
                    + SCENE_HELP,
        parameters=types.Schema(type="OBJECT", properties={
            "escena": types.Schema(type="STRING", enum=[
                "Starting", "FullFace", "Talking", "Play", "OnlyScreen", "Ended"]),
        }, required=["escena"]),
    ),
    types.FunctionDeclaration(
        name="pausa",
        description="Manda el stream a la escena de pausa y mutea el micrófono. Solo si Morris "
                    "lo pide ('vámonos a pausa', 'ahorita vengo').",
    ),
    types.FunctionDeclaration(
        name="regresar",
        description="Regresa de la pausa a la escena anterior y restaura el micrófono. Solo si "
                    "Morris lo pide ('ya regresé', 'vámonos de vuelta').",
    ),
    types.FunctionDeclaration(
        name="marcar_clip",
        description="Marca este momento como clip para editar después. Solo si Morris lo pide "
                    "('márcalo', 'eso es clip').",
    ),
])
TOOL_ROUTES = {
    "cambiar_escena": lambda a: f"/scene/{a['escena']}",
    "pausa": lambda a: "/macro/pausa",
    "regresar": lambda a: "/macro/regresar",
    "marcar_clip": lambda a: "/marker?label=chayo",  # fallback: usual clip phrases never reach Gemini
}
# OBS tools are OFF: on the first live stream an escaleta notice ("Empieza 'Apertura'…")
# made Gemini switch OBS to Starting mid-game. Scene/pause/clip orders are parsed locally
# by the controller (scene_cmds.py, clips.py); Gemini only talks.
GEMINI_OBS_TOOLS = os.environ.get("GEMINI_OBS_TOOLS", "0") == "1"
config.tools = [OBS_TOOLS] if GEMINI_OBS_TOOLS else []
# Search only when the controller says the question needs live data: with the tool always
# on, Gemini searched even for things already in the dossier (first audio 2 s -> 6-8 s).
config_search = config.model_copy(
    update={"tools": config.tools + [types.Tool(google_search=types.GoogleSearch())]})


async def run_tool(call) -> dict:
    """Execute one Chayo tool call against the controller's existing endpoints."""
    route = TOOL_ROUTES.get(call.name)
    if not route:
        return {"error": f"herramienta desconocida: {call.name}"}
    url = CONTROLLER_URL + route(call.args or {})

    def get():
        with urllib.request.urlopen(url, timeout=10) as r:
            return json.load(r)
    try:
        result = await asyncio.to_thread(get)
        log.info("Herramienta %s %s -> %s", call.name, call.args, result)
        return {"ok": True, "resultado": result}
    except Exception as e:
        log.warning("Herramienta %s falló: %s", call.name, e)
        return {"ok": False, "error": str(e)}

app = FastAPI(title="Chayo voice (Gemini Live)")
jobs: dict[str, asyncio.Queue] = {}


class Job(BaseModel):
    mode: str  # "say" | "reply"
    text: str
    question: str = ""  # what Morris said (reply mode), kept in the short dialogue memory
    search: bool = False  # enable Google Search for this answer (live data only)


# Short dialogue memory: each Live session is new, so recent exchanges are replayed in the
# prompt; this is what makes "repítemelo" work.
history: list[tuple[float, str, str]] = []  # (time, Morris said, Chayo answered)
HISTORY_TURNS = 4
HISTORY_TTL_S = 600


def month_spend() -> float:
    month = time.strftime("%Y-%m")
    path = DATA / "gemini_usage.jsonl"
    if not path.exists():
        return 0.0
    total = 0.0
    for line in path.read_text(encoding="utf-8").splitlines():
        e = json.loads(line)
        if e["t"].startswith(month):
            total += e["usd"]
    return total


def record_usage(job: Job, usage, first_audio: float | None, said: str):
    tin = getattr(usage, "prompt_token_count", 0) or 0
    tout = getattr(usage, "response_token_count", 0) or 0
    usd = tin * PRICE_IN_TEXT / 1e6 + tout * PRICE_OUT_AUDIO / 1e6
    entry = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "mode": job.mode, "in": tin, "out": tout,
             "usd": round(usd, 6), "first_audio_s": first_audio, "said": said}
    with open(DATA / "gemini_usage.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    log.info("Gemini %s: primer audio %.2fs, $%.4f: %s", job.mode, first_audio or -1, usd, said)


# --- variety: Chayo said "Nombre, compadre" / "Ya estuvo" / "compadre" in nearly every answer ---
spoken: deque[str] = deque(maxlen=12)  # everything she said lately (any mode)
MULETILLAS = ["compadre", "nombre", "ya estuvo", "ándale", "pélalos", "eso mero", "jajaja",
              "colmillo", "al tiro", "la raza", "morris", "mero", "ahí está"]
PHRASES = Path(os.environ.get("PHRASES", "/config/frases.yaml"))
_styles: tuple[float, list[str]] = (0.0, [])
_style_bag: list[str] = []


def _next_style() -> str:
    """Shuffle bag over the 100+ 'estilos' in frases.yaml (reloaded when the file changes)."""
    global _styles, _style_bag
    try:
        mtime = PHRASES.stat().st_mtime
        if mtime != _styles[0]:
            _styles = (mtime, (yaml.safe_load(PHRASES.read_text(encoding="utf-8")) or {}).get("estilos") or [])
            _style_bag = []
    except Exception:
        return ""
    if not _style_bag:
        _style_bag = random.sample(_styles[1], len(_styles[1]))
    return _style_bag.pop() if _style_bag else ""


def variety_note() -> str:
    last = [s.lower() for s in list(spoken)[-4:]]
    banned = [m for m in MULETILLAS if any(m in s for s in last)]
    style = _next_style()
    return (("\n\nLo que dijiste hace poco (NO repitas sus ideas, su arranque ni sus frases):\n- "
             + "\n- ".join(list(spoken)[-6:]) if spoken else "")
            + (f"\nEn esta respuesta NO uses: {', '.join(banned)}." if banned else "")
            + (f"\nEstilo para esta respuesta: {style}" if style else ""))


FIRST_AUDIO_TIMEOUT_S = float(os.environ.get("FIRST_AUDIO_TIMEOUT_S", "8"))
SEARCH_FIRST_AUDIO_TIMEOUT_S = float(os.environ.get("SEARCH_FIRST_AUDIO_TIMEOUT_S", "12"))
TOTAL_TIMEOUT_S = float(os.environ.get("TOTAL_TIMEOUT_S", "25"))


async def run_job(job: Job, q: asyncio.Queue):
    """Run one answer with deadlines; a search answer that stalls (Google overloaded: first
    audio took 29 s and blocked every later answer) is retried once without search."""
    started = await _run_job_once(job, q)
    if not started:  # one fresh retry (without search) instead of leaving Morris unanswered
        log.warning("Sin respuesta a tiempo; reintento%s", " sin búsqueda" if job.search else "")
        await _run_job_once(job.model_copy(update={"search": False}), q)
    await q.put(None)  # end of stream


async def _run_job_once(job: Job, q: asyncio.Queue) -> bool:
    """Returns True if any audio was produced."""
    first_deadline = SEARCH_FIRST_AUDIO_TIMEOUT_S if job.search else FIRST_AUDIO_TIMEOUT_S
    state = {"first": None}
    try:
        await asyncio.wait_for(_stream_answer(job, q, state, first_deadline), TOTAL_TIMEOUT_S)
    except asyncio.TimeoutError:
        log.warning("Gemini excedió el tiempo (%s)", "sin primer audio" if not state["first"]
                    else "respuesta larga")
    return state["first"] is not None


async def _stream_answer(job: Job, q: asyncio.Queue, state: dict, first_deadline: float):
    # A visible marker like "DI:" leaked into the spoken audio; plain instruction instead
    if job.mode == "say":
        text = f"Repite textualmente esta frase con tu voz y nada más: {job.text}"
    else:
        cutoff = time.time() - HISTORY_TTL_S
        recent = [(q, a) for t0, q, a in history if t0 >= cutoff][-HISTORY_TURNS:]
        memo = "".join(f"- Morris: \"{q}\" / Tú: \"{a}\"\n" for q, a in recent)
        text = (("Conversación reciente contigo (para seguimiento como 'repítemelo'; no la "
                 "vuelvas a contestar):\n" + memo + "\n") if memo else "") + job.text \
            + variety_note()
    said, usage = [], None
    t = time.time()
    got_audio = asyncio.Event()

    # After a tool call the model speaks its confirmation again ("Play listo.Play listo."):
    # if it already spoke before the tool call, the post-tool speech is dropped.
    mute_after_tool = False

    async def receive(session):
        nonlocal usage, mute_after_tool
        async for msg in session.receive():
            if msg.data and not mute_after_tool:
                if state["first"] is None:
                    state["first"] = round(time.time() - t, 2)
                    got_audio.set()
                await q.put(msg.data)
            if msg.tool_call and msg.tool_call.function_calls:
                mute_after_tool = state["first"] is not None
                responses = [
                    types.FunctionResponse(id=fc.id, name=fc.name, response=await run_tool(fc))
                    for fc in msg.tool_call.function_calls
                ]
                await session.send_tool_response(function_responses=responses)
                continue
            sc = msg.server_content
            if sc and sc.output_transcription and sc.output_transcription.text and not mute_after_tool:
                said.append(sc.output_transcription.text)
            if msg.usage_metadata:
                usage = msg.usage_metadata
            if sc and sc.turn_complete:
                break

    try:
        cfg = config_search if job.search else config
        async with client.aio.live.connect(model=MODEL, config=cfg) as session:
            await session.send_client_content(
                turns=types.Content(role="user", parts=[types.Part(text=text)]), turn_complete=True)
            task = asyncio.create_task(receive(session))
            try:
                await asyncio.wait_for(got_audio.wait(), first_deadline)
            except asyncio.TimeoutError:
                task.cancel()
                log.warning("Sin primer audio en %.0fs (búsqueda=%s)", first_deadline, job.search)
                return
            await task
    except Exception as e:
        log.warning("Gemini falló: %s", e)
    finally:
        answer = "".join(said).strip()
        if answer:
            spoken.append(answer)
        if job.mode == "reply" and job.question and answer:
            history.append((time.time(), job.question, answer))
            del history[:-HISTORY_TURNS * 2]
        if usage:
            record_usage(job, usage, state["first"], answer)


# --- trending topics for podcast days (free sources: no X API, it costs ~$200/month) ---
UA = {"User-Agent": "Mozilla/5.0 ProducerIA/1.0"}
TREND_GEOS = {"MX": "México", "AR": "Argentina", "CO": "Colombia", "CL": "Chile", "PE": "Perú",
              "ES": "España", "GB": "Reino Unido", "US": "Estados Unidos"}
NEWS_FEEDS = [  # (label, url)
    *[(f"Google News {sec.lower()} {gl}",
       f"https://news.google.com/rss/headlines/section/topic/{sec}?hl={hl}&gl={gl}&ceid={gl}:{ce}")
      for sec in ("ENTERTAINMENT", "TECHNOLOGY")
      for gl, hl, ce in (("MX", "es-419", "es-419"), ("ES", "es", "es"), ("US", "en-US", "en"))],
    *[(f"Google News '{q}'", f"https://news.google.com/rss/search?q={urllib.parse.quote(q)}+when:3d"
                             f"&hl=es-419&gl=MX&ceid=MX:es-419")
      for q in ("videojuegos", "streamer viral", "música estreno", "tendencia redes sociales")],
    *[(f"Reddit r/{sub} (top del día)", f"https://www.reddit.com/r/{sub}/top/.rss?t=day&limit=15")
      for sub in ("LivestreamFail", "gaming", "Music", "videos")],
]
# Politics, religion, tragedies and markets never reach the model (it also gets the rule)
OFF_TOPIC = re.compile(
    r"elecci|president|gobiern|senad|diputad|congreso|partido|trump|biden|harris|sheinbaum|milei"
    r"|petro\b|boric|s[aá]nchez\b|ayuso|\bvox\b|\bmorena\b|\bpri\b|\biran\b|israel"
    r"|gaza|palestin|ucrania|ukrain|rusia|russia|putin|\botan\b|\bnato\b|militar|terroris"
    r"|asesin|murder|homicid|tiroteo|shooting|funeral|accidente|sismo"
    r"|terremoto|hurac|iglesia|church|\bpapa\b|\bpope\b|vatican|religi|\bmisa\b|islam|cristian"
    r"|pensi[oó]n|bienestar|impuesto|inflaci|nasdaq|dow jones|\bstocks?\b|\bbolsa\b|bitcoin"
    r"|crypto|\bpltr\b|\bqqqm?\b|s&p|deporta|migra|c[aá]rcel|prison",
    re.I)  # games stay: God of War, Red Dead, Attack on Titan, "bombazo"…


def _rss(url: str, limit: int = 15) -> list[dict]:
    """Title / date / traffic / link of an RSS or Atom feed (regex: no XML deps, feeds are tiny)."""
    body = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=15).read().decode(
        "utf-8", "ignore")
    items = []
    for block in re.findall(r"<(?:item|entry)\b.*?</(?:item|entry)>", body, re.S)[:limit]:
        def tag(name):
            m = re.search(rf"<{name}[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{name}>", block, re.S)
            return re.sub(r"<[^>]+>|&#39;|&quot;|&amp;", " ", m.group(1)).strip() if m else ""
        link = tag("link") or (re.search(r'<link[^>]*href="([^"]+)"', block) or [None, ""])[1]
        items.append({"titulo": re.sub(r"\s+", " ", tag("title")), "fecha": tag("pubDate") or tag("updated"),
                      "trafico": tag("ht:approx_traffic"), "url": link})
    return items


def _collect_trends() -> list[str]:
    jobs = [(f"Google Trends {name} (búsquedas)", f"https://trends.google.com/trending/rss?geo={geo}")
            for geo, name in TREND_GEOS.items()] + NEWS_FEEDS
    lines = []
    for label, url in jobs:
        try:
            for it in _rss(url):
                if it["titulo"] and not OFF_TOPIC.search(it["titulo"]):
                    extra = f" · {it['trafico']} búsquedas" if it["trafico"] else ""
                    lines.append(f"[{label}{extra} · {it['fecha'][:22]}] {it['titulo'][:160]}")
        except Exception as e:
            log.warning("Tendencias: %s falló (%s)", label, e)
    return lines


class Trends(BaseModel):
    refresh: bool = False


@app.post("/trends")
async def trends(req: Trends):
    """5 trending topics (lifestyle, music, tech, games, streamers/viral) for a podcast day."""
    cache = DATA / "tendencias" / f"{time.strftime('%Y-%m-%d_%H')}.json"
    if cache.exists() and not req.refresh:  # one search per hour is enough
        return json.loads(cache.read_text(encoding="utf-8"))
    if month_spend() >= BUDGET_USD:
        raise HTTPException(503, f"Presupuesto mensual alcanzado (${BUDGET_USD})")
    signals = await asyncio.to_thread(_collect_trends)
    if not signals:
        raise HTTPException(503, "No se pudieron leer las fuentes de tendencias")
    today = time.strftime("%d/%m/%Y")
    prompt = f"""Hoy es {today}. Eres productora de un streamer mexicano (audiencia 20-36 años,
LATAM, España y EE. UU.). Abajo van señales REALES de las últimas horas: Google Trends por país,
Google News (entretenimiento, tecnología, búsquedas) y lo más votado del día en Reddit
(LivestreamFail = lo viral entre streamers).

Elige los 5 MEJORES temas para platicar hoy en vivo y sacar clips virales:
- Categorías: estilo de vida, música, tecnología, videojuegos, streamers / viralidad en internet.
  Que sean variados (no 5 de lo mismo) y de interés para LATAM, Europa o EE. UU.
- PROHIBIDO: política, religión, guerras, tragedias, crímenes, muertes, finanzas/bolsa, deportes
  de resultados. Si una señal toca eso, descártala.
- Verifica cada tema con la búsqueda de Google: que sea real y de estos días. No inventes
  datos ni cifras; si no puedes confirmarlo, no lo elijas.
- 'senal' = de qué fuente(s) sale (ej. "Google Trends MX 200K+ búsquedas", "Reddit
  LivestreamFail top del día"). 'fuente' = nombre del medio que lo confirma.

Devuelve SOLO un JSON (lista de 5 objetos), sin texto extra:
[{{"tema": "título corto para la escaleta", "categoria": "...", "region": "...",
"por_que": "qué pasó y cuándo (1-2 frases, con fecha)", "senal": "...", "fuente": "...",
"angulo": "cómo lo platica Morris para que enganche (1 frase)",
"gancho_3s": "frase de máximo 12 palabras para abrir el clip (sin cifras inventadas)",
"potencial": "alto|medio"}}]

SEÑALES:
""" + "\n".join(signals[:260])
    t = time.time()
    resp = None
    for model in [RESEARCH_MODEL, *[m for m in GENERATE_MODELS if m != RESEARCH_MODEL]]:
        try:
            resp = await client.aio.models.generate_content(
                model=model, contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.4, tools=[types.Tool(google_search=types.GoogleSearch())]))
            break
        except Exception as e:
            log.warning("Tendencias con %s falló: %s", model, str(e)[:120])
    if resp is None:
        raise HTTPException(503, "Ningún modelo disponible")
    text = resp.text or ""
    try:
        items, _ = json.JSONDecoder().raw_decode(text[text.find("["):])
    except ValueError:
        raise HTTPException(502, "La respuesta no trajo la lista de temas; intenta de nuevo")
    items = [i for i in items if isinstance(i, dict) and i.get("tema")
             and not OFF_TOPIC.search(f"{i.get('tema')} {i.get('por_que', '')}")][:5]
    u = resp.usage_metadata
    tin, tout = (u.prompt_token_count or 0), (u.candidates_token_count or 0)
    usd = tin * PRICE_RESEARCH_IN / 1e6 + tout * PRICE_RESEARCH_OUT / 1e6
    with open(DATA / "gemini_usage.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "mode": "trends",
                            "in": tin, "out": tout, "usd": round(usd, 6),
                            "first_audio_s": None, "said": f"{len(items)} temas"}, ensure_ascii=False) + "\n")
    log.info("Tendencias: %d señales -> %d temas en %.1fs, $%.4f", len(signals), len(items),
             time.time() - t, usd)
    result = {"generado": time.strftime("%Y-%m-%d %H:%M"), "senales": len(signals), "temas": items}
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


RESEARCH_MODEL = os.environ.get("RESEARCH_MODEL", "gemini-flash-latest")
PRICE_RESEARCH_IN = float(os.environ.get("PRICE_RESEARCH_IN", "0.30"))
PRICE_RESEARCH_OUT = float(os.environ.get("PRICE_RESEARCH_OUT", "2.50"))


class Research(BaseModel):
    topic: str
    kind: str = "juego"  # juego | tema (podcast topic)


@app.post("/research")
async def research(req: Research):
    """Background dossier (text, Google Search grounded) so Chayo already knows the game."""
    if month_spend() >= BUDGET_USD:
        raise HTTPException(503, f"Presupuesto mensual alcanzado (${BUDGET_USD})")
    today = time.strftime("%d/%m/%Y")
    if req.kind == "tema":
        prompt = (
            f"Hoy es {today}: usa información vigente a esta fecha (\"este año\", \"fin de año\" "
            "y \"lo más reciente\" son respecto a hoy; no presentes como futuro algo que ya pasó). "
            f"Investiga en internet el tema \"{req.topic}\" para un podcast en vivo de un streamer "
            "mexicano (audiencia de 20 a 36 años). En español, máximo 320 palabras, viñetas cortas: "
            "contexto rápido; lo más reciente con fechas; 3 datos sorprendentes verificables; "
            "posturas encontradas o polémica sana; 3 preguntas para el chat. Solo hechos "
            "verificables; si algo es rumor, dilo."
        )
    else:
        prompt = (
            f"Hoy es {today}. Investiga en internet el videojuego \"{req.topic}\" y escribe en español un expediente "
            "breve (máximo 180 palabras) para la productora de un streamer: qué tipo de juego es "
            "(género), temporada/actualización más reciente y su fecha, mecánicas clave, "
            "armas/objetos/estrategias populares y datos curiosos para comentar. Solo hechos "
            "verificables, en viñetas cortas."
        )
    t = time.time()
    resp = None
    for model in [RESEARCH_MODEL, *[m for m in GENERATE_MODELS if m != RESEARCH_MODEL]]:
        try:  # 503 "high demand" was frequent: fall back to the next model
            resp = await client.aio.models.generate_content(
                model=model, contents=prompt,
                config=types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())]),
            )
            break
        except Exception as e:
            log.warning("Investigación con %s falló: %s", model, str(e)[:120])
    if resp is None:
        raise HTTPException(503, "Ningún modelo disponible para investigar")
    u = resp.usage_metadata
    tin, tout = (u.prompt_token_count or 0), (u.candidates_token_count or 0)
    usd = tin * PRICE_RESEARCH_IN / 1e6 + tout * PRICE_RESEARCH_OUT / 1e6
    with open(DATA / "gemini_usage.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "mode": "research",
                            "in": tin, "out": tout, "usd": round(usd, 6),
                            "first_audio_s": None, "said": req.topic}, ensure_ascii=False) + "\n")
    log.info("Investigación '%s' en %.1fs, $%.4f", req.topic, time.time() - t, usd)
    return {"topic": req.topic, "summary": (resp.text or "").strip()}


GENERATE_MODELS = os.environ.get(
    "GENERATE_MODELS",
    "gemini-3-flash-preview,gemini-flash-latest,gemini-3.1-flash-lite,gemini-flash-lite-latest",
).split(",")


class Generate(BaseModel):
    prompt: str
    json_output: bool = False


@app.post("/generate")
async def generate(req: Generate):
    """Plain text/JSON generation (escaletas…), trying the next model when one is overloaded."""
    if month_spend() >= BUDGET_USD:
        raise HTTPException(503, f"Presupuesto mensual alcanzado (${BUDGET_USD})")
    cfg = types.GenerateContentConfig(
        temperature=0.9, response_mime_type="application/json" if req.json_output else None)
    last_error = None
    attempts = [(m, 0) for m in GENERATE_MODELS] + [(GENERATE_MODELS[0], 15)]
    for model, wait in attempts:  # 503 high demand: next model, then one late retry
        await asyncio.sleep(wait)
        try:
            resp = await client.aio.models.generate_content(model=model, contents=req.prompt,
                                                            config=cfg)
        except Exception as e:
            last_error = e
            log.warning("Generación con %s falló: %s", model, str(e)[:120])
            continue
        u = resp.usage_metadata
        tin, tout = (u.prompt_token_count or 0), (u.candidates_token_count or 0)
        usd = tin * PRICE_RESEARCH_IN / 1e6 + tout * PRICE_RESEARCH_OUT / 1e6
        with open(DATA / "gemini_usage.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "mode": "generate",
                                "in": tin, "out": tout, "usd": round(usd, 6),
                                "first_audio_s": None, "said": model}, ensure_ascii=False) + "\n")
        return {"model": model, "text": resp.text or ""}
    raise HTTPException(503, f"Ningún modelo disponible: {last_error}")


@app.get("/health")
def health():
    return {"model": MODEL, "voice": VOICE, "month_usd": round(month_spend(), 4), "budget": BUDGET_USD}


@app.get("/usage")
def usage():
    return {"month_usd": round(month_spend(), 4), "budget": BUDGET_USD}


@app.post("/jobs")
async def create_job(job: Job):
    if month_spend() >= BUDGET_USD:
        raise HTTPException(503, f"Presupuesto mensual alcanzado (${BUDGET_USD})")
    jid = uuid.uuid4().hex
    q: asyncio.Queue = asyncio.Queue()
    jobs[jid] = q
    asyncio.create_task(run_job(job, q))
    return {"id": jid}


@app.get("/stream/{jid}")
async def stream(jid: str):
    q = jobs.get(jid)
    if q is None:
        raise HTTPException(404, "Job desconocido")

    async def gen():
        try:
            while (chunk := await q.get()) is not None:
                yield chunk
        finally:
            jobs.pop(jid, None)

    return StreamingResponse(gen(), media_type="audio/L16; rate=24000; channels=1")
