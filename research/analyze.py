"""Study a streamer's FORMAT from sampled transcripts and turn it into original ideas for
MrMorrisGamer + Chayo (never copying lines or segments)."""
import os
import sys
from pathlib import Path

from google import genai
from google.genai import types

TRANSCRIPTS = Path("/data/research/transcripts")
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/data/research/analisis.md")
PERSONA = Path("/config/personaje.md").read_text(encoding="utf-8")
MODEL = os.environ.get("ANALYSIS_MODEL", "gemini-flash-latest")

samples = []
for f in sorted(TRANSCRIPTS.glob("*.txt")):
    vod, part = f.stem.split("_", 1)
    samples.append(f"### VOD {vod} — muestra '{part}'\n{f.read_text(encoding='utf-8')}")

PROMPT = f"""Eres productor/a experto en streaming en español. Abajo hay transcripciones de muestras
de 3 streams recientes y exitosos (220-280 mil vistas) del streamer mexicano ElMariana (serie de
juegos de terror). De cada stream hay: inicio (12 min), tramos al 25/50/75 % (8 min) y cierre (8 min).

PARTE 1 — ANÁLISIS DEL FORMATO (no del contenido literal):
1. Gancho de apertura: cómo arranca, qué promete, cuánto tarda en entrar al juego.
2. Ritmo y energía: cada cuánto cambia de tema/dinámica, cómo sostiene la energía, silencios.
3. Interacción con el chat: cómo lee, responde, nombra gente, convierte el chat en contenido.
4. Bits y segmentos recurrentes: dinámicas que repite (sin copiar frases).
5. Humor: tipo de humor, exageración, auto-burla, reacciones.
6. Momentos "clipeables": qué patrón tienen.
7. Cierre: cómo termina y qué deja para la próxima.
8. Llamados a la acción y monetización: cómo los mete sin cortar el ritmo.

PARTE 2 — TRADUCCIÓN A UNA IDENTIDAD PROPIA para MrMorrisGamer:
- Streamer mexicano del norte, juega shooters/extracción (ARC Raiders, War Dogs) y otros.
- Audiencia MUY pequeña ahorita (casi nadie en vivo), objetivo 20-36 años; necesita retener a
  los pocos que entran y crecer. Usa a Chayo, una productora IA que le habla al oído (ficha abajo).
- NO copies frases, nombres de segmentos ni bits de ElMariana. Extrae el PRINCIPIO de lo que
  funciona y propón versiones ORIGINALES con identidad norteña/regia, adaptadas a un canal chico.
Entrega:
a) 6-8 segmentos recurrentes ORIGINALES con nombre propio, cómo se juegan y cada cuánto.
b) Plantilla de escaleta para stream de 3-5 h (bloques con minutos, objetivo y dinámica de cada uno),
   incluyendo gancho de apertura de 60 s y cierre con gancho.
c) Reglas para el "push de energía" de Chayo (qué detectar y qué tipo de empujón dar).
d) 10 técnicas para canal chico: cómo hablar cuando hay 0-3 personas, cómo convertir a cada
   espectador que llega, cómo generar clips para redes.
e) 10 cosas que NO hacer.
Responde en español, en Markdown, concreto y accionable.

--- FICHA DE CHAYO ---
{PERSONA}

--- TRANSCRIPCIONES ---
""" + "\n\n".join(samples)

client = genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip().strip('"'))
resp = client.models.generate_content(model=MODEL, contents=PROMPT,
                                      config=types.GenerateContentConfig(temperature=0.6))
OUT.write_text(resp.text, encoding="utf-8")
u = resp.usage_metadata
cost = (u.prompt_token_count or 0) * 0.30 / 1e6 + (u.candidates_token_count or 0) * 2.50 / 1e6
print(f"OK {OUT} | tokens in={u.prompt_token_count} out={u.candidates_token_count} | ~${cost:.3f}")
