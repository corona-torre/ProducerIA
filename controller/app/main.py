"""ProducerIA controller — HTTP API for Stream Deck / voice / AI layers.

All endpoints accept GET so a Stream Deck HTTP action can call them directly.
"""
import json
import logging
import os
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel

from .brain import Brain, is_addressed
from .chat import Chat
from .chayo import Chayo
from .clips import ClipLog
from .energy import Energy
from .escaleta import Escaleta
from .context import Context
from . import scene_cmds
from .macros import MacroRunner
from .memoria import Memoria
from .obs_client import OBS
from .preflight import Preflight

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
# obsws_python logs the password in plain text at INFO level
logging.getLogger("obsws_python").setLevel(logging.WARNING)
log = logging.getLogger("controller")

CFG = yaml.safe_load(Path(os.environ["SHOW_CONFIG"]).read_text(encoding="utf-8"))
DATA = Path(os.environ.get("DATA_DIR", "/data"))
DATA.mkdir(parents=True, exist_ok=True)

obs = OBS(os.environ["OBS_HOST"], int(os.environ["OBS_PORT"]), os.environ["OBS_PASSWORD"])
macros = MacroRunner(obs, CFG)
CHAYO_CFG = yaml.safe_load(Path(os.environ["CHAYO_CONFIG"]).read_text(encoding="utf-8"))
chayo = Chayo(
    os.environ.get("VOICE_URL", "http://voice:8766"), CHAYO_CFG,
    backend=os.environ.get("VOICE_BACKEND", "local"),
    gemini_url=os.environ.get("GEMINI_URL", "http://gemini:8768"),
    gemini_public_url=os.environ.get("GEMINI_PUBLIC_URL", "http://127.0.0.1:8768"),
)
chayo.load_phrases(Path(os.environ["CHAYO_CONFIG"]).parent / "frases.yaml")
MODES = ("manual", "suggest", "auto")
state = {"mode": "manual"}

app = FastAPI(title="ProducerIA")


def log_action(kind: str, **data):
    entry = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind, **data}
    with open(DATA / "actions.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def obs_call(fn, *args):
    try:
        return fn(*args)
    except KeyError as e:
        raise HTTPException(404, f"No existe: {e}")
    except Exception as e:
        raise HTTPException(503, f"OBS: {e}")


@app.get("/status")
def status():
    connected = obs.connected
    return {
        "obs": connected,
        "mode": state["mode"],
        "scene": obs.current_scene() if connected else None,
        "timecodes": obs.timecodes() if connected else None,
    }


@app.get("/scene/{key}")
def scene(key: str):
    result = obs_call(macros.switch, key)
    log_action("scene", key=key, source="manual", **result)
    return result


@app.get("/macro/{name}")
def macro(name: str):
    done = obs_call(macros.run, name)
    log_action("macro", name=name, steps=done)
    return {"macro": name, "steps": done}


@app.get("/mode/{mode}")
def set_mode(mode: str):
    if mode not in MODES:
        raise HTTPException(400, f"Modos: {MODES}")
    state["mode"] = mode
    log_action("mode", mode=mode)
    return state


@app.get("/panic")
def panic():
    state["mode"] = "manual"
    if CFG.get("panic_scene"):
        obs_call(macros.switch, CFG["panic_scene"])
    log_action("panic")
    return {"mode": "manual", "panic": True}


@app.get("/chayo/event/{event}")
def chayo_event(event: str):
    try:
        text = chayo.pick(event)
    except KeyError:
        raise HTTPException(404, f"Evento desconocido: {event}")
    queued = chayo.say(text)
    log_action("chayo", event=event, text=text, queued=queued)
    return {"event": event, "text": text, "queued": queued}


@app.get("/chayo/say")
def chayo_say(text: str):
    queued = chayo.say(text)
    log_action("chayo", event="say", text=text, queued=queued)
    return {"text": text, "queued": queued}


@app.get("/chayo/next")
def chayo_next():
    """Polled by the host audio bridge; 204 when nothing is pending."""
    item = chayo.next_audio()
    if item is None:
        return Response(status_code=204)
    if isinstance(item, dict):  # Gemini: the bridge streams it from the given URL
        return item
    return Response(item, media_type="audio/wav")


@app.get("/chayo/status")
def chayo_status():
    return {"voice_ready": chayo.voice_ready(), "pending": chayo.jobs.qsize(),
            "queued_audio": chayo.audio.qsize()}


heard: deque = deque(maxlen=500)  # rolling transcript of the presenter
brain = Brain(
    os.environ.get("LLM_URL", "http://llm:11434"), os.environ.get("LLM_MODEL", "qwen3:4b"),
    Path(os.environ.get("PERSONA", "/config/personaje.md")), chayo, heard,
    CHAYO_CFG.get("brain", {}), DATA,
)


LOCAL_TZ = ZoneInfo(os.environ.get("LOCAL_TZ", "America/Mexico_City"))
game_ctx = Context(
    os.environ.get("GEMINI_URL", "http://gemini:8768"),
    os.environ.get("LLM_URL", "http://llm:11434"), os.environ.get("LLM_MODEL", "qwen3:4b"),
    heard, DATA, CHAYO_CFG.get("context", {}),
)


def brain_context() -> dict:
    ctx = {"hora": datetime.now(LOCAL_TZ).strftime("%H:%M"), "modo": state["mode"],
           **game_ctx.as_dict()}
    try:
        ctx["escena"] = obs.current_scene()
        ctx["tiempo_al_aire"] = obs.timecodes().get("stream")
    except Exception:
        pass
    return ctx


brain.context_fn = brain_context
brain.dossier_fn = lambda: game_ctx.dossier
chat = Chat(os.environ.get("SSN_SESSION", "").strip().strip('"'), DATA)
# Clips also record which escaleta phase/block they came from (escaleta is created below)
clip_log = ClipLog(DATA, obs, heard, lambda: {**brain_context(), **escaleta.current()})
clip_log.line = chayo.line  # varied confirmations
energy = Energy(heard, lambda: listening()[0], brain_context, chayo, CHAYO_CFG.get("energy", {}))
memoria = Memoria(DATA, os.environ.get("GEMINI_URL", "http://gemini:8768"), heard,
                  lambda: listening()[0])
energy.memory = memoria
brain.memory_fn = lambda: memoria.context(10)


def current_scene_safe() -> str | None:
    try:
        return obs.current_scene()
    except Exception:
        return None


escaleta = Escaleta(os.environ.get("GEMINI_URL", "http://gemini:8768"), DATA,
                    Path(os.environ["SHOW_CONFIG"]).parent, game_ctx, chayo,
                    lambda: listening()[0], current_scene_safe)
escaleta.memory = memoria  # personal dynamics use what Chayo knows about Morris
# During gameplay / podcast a silence is first answered with one of today's "silencio" comodines
energy.silence_hook = escaleta.silence_comodin
preflight = Preflight(obs, escaleta, chayo, os.environ.get("GEMINI_URL", "http://gemini:8768"),
                      DATA)


@app.post("/host/stats")
def host_stats(stats: dict):
    """The host bridge reports free RAM and the recording disk; it gets OBS's record folder back."""
    return preflight.on_host(stats)


@app.get("/chequeo")
def chequeo():
    """Pre-stream check shown on the escaleta page."""
    return preflight.summary()


@app.get("/escaleta/fase/{fase}")
def escaleta_fase(fase: str):
    escaleta.set_phase(fase)
    return escaleta.state()


@app.get("/escaleta/comodin/{momento}")
def escaleta_comodin(momento: str):
    """Ask for a comodín by hand (muerte | logro | espera | susto | silencio | chat)."""
    return {"comodin": escaleta.comodin(momento)}


@app.get("/escaleta/generar")
def escaleta_generar(horas: float = 4, formato: str = "juego", juego: str = "", temas: str = ""):
    """formato=juego (juego= opcional, si no el detectado) | formato=podcast&temas=a|b|c"""
    try:
        plan = escaleta.generate(horas, formato, juego.strip() or None,
                                 temas.replace("\n", "|").split("|"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(503, f"No se pudo generar la escaleta: {e}")
    log_action("escaleta", formato=formato, titulo=plan.get("titulo_stream"))
    return plan


@app.get("/memoria")
def memoria_list():
    """What Chayo learned about Morris (shown on the escaleta page, newest first)."""
    return {"datos": memoria.items()[::-1]}


@app.get("/memoria/borrar/{item_id}")
def memoria_borrar(item_id: str):
    if not memoria.delete(item_id):
        raise HTTPException(404, "No existe")
    return {"ok": True}


@app.get("/memoria/aprender")
def memoria_aprender():
    """Learn from recordings transcribed off-stream (data/transcripciones/*.jsonl), each once.
    Live streams are learned as they happen (every 10 min), so transcript.jsonl isn't re-read."""
    done_file = DATA / "memoria" / "aprendidos.json"
    done = set(json.loads(done_file.read_text(encoding="utf-8"))) if done_file.exists() else set()
    files = sorted((DATA / "transcripciones").glob("*.jsonl"))
    added, learned = 0, []
    for path in files:
        key = f"{path.name}:{path.stat().st_size}" if path.exists() else None
        if not key or key in done:
            continue
        added += memoria.backfill(path)
        done.add(key)
        learned.append(path.name)
        done_file.write_text(json.dumps(sorted(done)), encoding="utf-8")
    return {"nuevos": added, "archivos": learned}


@app.get("/escaleta/verificar")
def escaleta_verificar():
    """Re-check today's active rundown for invented facts and save the corrected one."""
    if not escaleta.plan:
        return {"ok": False, "error": "Sin escaleta activa"}
    plan = escaleta.verify(dict(escaleta.plan))
    path = DATA / "escaletas" / f"{plan.get('fecha')}.json"
    path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    escaleta.plan = plan
    return {"ok": True, "cambios": plan.get("verificacion")}


@app.get("/escaleta/tendencias")
def escaleta_tendencias(refrescar: bool = False):
    """5 trending topics (Google Trends/News + Reddit, checked with Google Search) for podcast days."""
    req = urllib.request.Request(f"{os.environ.get('GEMINI_URL', 'http://gemini:8768')}/trends",
                                 data=json.dumps({"refresh": refrescar}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=200) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise HTTPException(e.code, json.loads(e.read() or b"{}").get("detail", str(e)))
    except Exception as e:
        raise HTTPException(503, f"No se pudieron buscar tendencias: {e}")


@app.get("/escaleta/state")
def escaleta_state():
    return escaleta.state()


@app.get("/escaleta/iniciar")
def escaleta_iniciar():
    try:
        escaleta.start()
    except ValueError as e:
        raise HTTPException(400, str(e))
    return escaleta.state()


@app.get("/escaleta/guardadas")
def escaleta_guardadas():
    return {"escaletas": escaleta.saved()}


@app.get("/escaleta/cargar/{nombre}")
def escaleta_cargar(nombre: str):
    try:
        escaleta.load(nombre)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return escaleta.state()


@app.get("/escaleta/detener")
def escaleta_detener():
    escaleta.stop()
    return escaleta.state()


@app.get("/clips/recent")
def clips_recent(limit: int = 30):
    return clip_log.recent(limit)


@app.get("/escaleta/siguiente")
def escaleta_siguiente():
    escaleta.move(1)
    return escaleta.state()


@app.get("/escaleta/anterior")
def escaleta_anterior():
    escaleta.move(-1)
    return escaleta.state()


@app.get("/escaleta/view", response_class=HTMLResponse)
def escaleta_view():
    return (Path(__file__).parent / "static" / "escaleta.html").read_text(encoding="utf-8")


@app.get("/reporte")
def reporte(nombre: str = ""):
    """Post-stream objective reports (scripts/reporte_stream.py): list + one in Markdown."""
    files = sorted((DATA / "reportes").glob("*.md"), reverse=True)
    pick = next((f for f in files if f.stem == nombre), files[0] if files else None)
    return {"lista": [f.stem for f in files], "nombre": pick.stem if pick else None,
            "md": pick.read_text(encoding="utf-8") if pick else ""}


@app.get("/reporte/view", response_class=HTMLResponse)
def reporte_view():
    return (Path(__file__).parent / "static" / "reporte.html").read_text(encoding="utf-8")


@app.get("/escaleta/manual", response_class=HTMLResponse)
def escaleta_manual():
    return (Path(__file__).parent / "static" / "manual.html").read_text(encoding="utf-8")


@app.get("/energy/{state}")
def set_energy(state: str):
    """Stream Deck toggle for the energy push: on | off."""
    energy.enabled = state == "on"
    log_action("energy", enabled=energy.enabled)
    return {"energy_push": energy.enabled}
brain.chat_fn = lambda: chat.as_text(limit=6)


@app.get("/chat/recent")
def chat_recent(minutes: float = 5):
    return {"connected": chat.connected, "messages": chat.recent(minutes, 50)}


class Window(BaseModel):
    title: str
    exe: str = ""


@app.post("/context/window")
def post_window(w: Window):
    """The host bridge reports the foreground window (game detection)."""
    game_ctx.on_window(w.title, w.exe, w.path, w.fullscreen)
    return {"game": game_ctx.game}


@app.get("/game")
def set_game(name: str):
    """Set the current game by hand (Stream Deck / browser)."""
    game_ctx.set_game(name.strip())
    log_action("game", name=name)
    return {"game": game_ctx.game}


@app.get("/context/state")
def context_state():
    return {**game_ctx.as_dict(), "dossier": game_ctx.dossier}


class Heard(BaseModel):
    text: str
    start: float  # unix time
    end: float
    rms: float | None = None  # loudness of the utterance (energy push baseline)


LISTEN_MODES = ("auto", "on", "off")
state["listen"] = "auto"  # auto = only while OBS is streaming or recording


def listening() -> tuple[bool, str]:
    mode = state["listen"]
    if mode != "auto":
        return mode == "on", f"forzado ({mode})"
    try:
        tc = obs.timecodes()
    except Exception:
        return False, "OBS no disponible"
    if tc.get("stream") or tc.get("record"):
        return True, "OBS en stream/grabando"
    return False, "OBS sin stream ni grabación"


@app.get("/listening")
def get_listening():
    on, reason = listening()
    return {"listening": on, "mode": state["listen"], "reason": reason}


@app.get("/listen/{mode}")
def set_listen(mode: str):
    if mode not in LISTEN_MODES:
        raise HTTPException(400, f"Modos: {LISTEN_MODES}")
    state["listen"] = mode
    log_action("listen", mode=mode)
    return get_listening()


@app.post("/heard")
def post_heard(h: Heard):
    if not h.text or not listening()[0]:  # never keep what was said off-stream
        return {"ok": False}
    heard.append(h.model_dump())
    with open(DATA / "transcript.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(h.model_dump(), ensure_ascii=False) + "\n")
    energy.on_utterance(h.rms)
    # Clip commands are handled locally (exact timestamp, no wait for Gemini)
    if is_addressed(h.text):
        try:
            confirmation = clip_log.handle(h.text, h.start)
        except Exception as e:
            log.warning("Bitácora de clips falló: %s", e)
            confirmation = None
        if confirmation:
            chayo.say(confirmation)
            log_action("clip", text=h.text, confirmation=confirmation)
            return {"ok": True, "clip": confirmation}
        if order := scene_cmds.parse(h.text):
            kind, what = order
            try:
                if kind == "scene":
                    if macros.snapshot:  # paused: restore the mic before leaving the pause
                        macros.run("regresar")
                    result = macros.switch(what)
                    chayo.say(chayo.line("escena_lista", "Listo, {escena}.", escena=what))
                else:
                    steps = macros.run(what)
                    result = {"steps": steps}
                    chayo.say(chayo.line("sin_pausa", "No estabas en pausa.") if steps == ["sin pausa activa"] else
                              chayo.line("ya_en_pausa", "Ya estás en pausa.") if steps == ["ya activo"] else
                              chayo.line("pausa_lista", "Listo, a pausa.") if what == "pausa" else
                              chayo.line("regreso_listo", "Regresamos."))
                log_action(kind, key=what, source="voz", text=h.text)
                return {"ok": True, kind: what, "result": result}
            except Exception as e:
                log.warning("Orden de escena falló: %s", e)
                chayo.say(chayo.line("escena_error", "No pude cambiar la escena, usa el botón."))
                return {"ok": False}
        if ack := escaleta.voice_command(h.text):
            chayo.say(ack)
            log_action("escaleta_voz", text=h.text, ack=ack)
            return {"ok": True, "escaleta": ack}
    escaleta.on_heard(h.text)
    brain.on_heard(h.text)
    return {"ok": True}


@app.get("/context")
def context(minutes: float = 5):
    since = time.time() - minutes * 60
    return {"heard": [h for h in heard if h["end"] >= since]}


@app.get("/marker")
def marker(label: str = "clip"):
    """Stream Deck "Clip" button (and Chayo's clip tool): a point mark in the clip log."""
    tc = obs_call(obs.timecodes)
    entry = obs_call(clip_log.mark_button)
    log_action("marker", label=label, **tc)
    return {"marker": label, "clip": entry, **tc}
