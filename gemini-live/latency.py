"""Gemini Live smoke test: Chayo persona, text in -> audio out, time to first audio."""
import asyncio
import os
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf
from google import genai
from google.genai import types

OUT = Path("/out")
PERSONA = Path("/config/personaje.md").read_text(encoding="utf-8")
SYSTEM = (
    "Eres Chayo, productora de streams. Hablas al audífono del streamer Morris. "
    "Respuestas de 5 a 15 palabras, español mexicano con sabor norteño, nunca menciones lugares.\n"
    "FORMA DE HABLAR (muy importante): habla 'golpeado', como norteña de barrio: directa, seca, "
    "frases cortas y firmes, ritmo rápido. NADA fresa: no alargues las vocales, no uses tono "
    "cantadito ni de niña bien, no digas 'o sea' ni 'tipo', sin anglicismos. Voz relajada y "
    "segura, como alguien que ya se las sabe todas. A Morris nunca le digas 'raza'.\n"
    + PERSONA
)
if os.environ.get("ONE_QUESTION"):
    QUESTIONS = ["Morris dice: Chayo, ¿cómo voy? Llevo tres muertes seguidas."]
elif os.environ.get("SEARCH"):
    QUESTIONS = [
        "Morris dice: Chayo, ¿cómo está el clima ahorita en Monterrey?",
        "Morris dice: Chayo, ¿cuál es el platillo típico de Oaxaca?",
        "Morris dice: Chayo, ¿qué salió nuevo en la última actualización de Arc Raiders?",
    ]
elif os.environ.get("DICTION"):
    QUESTIONS = [f"Repite textualmente esta frase con tu voz y nada más: {s}" for s in [
        "Ahorita se arregla, compadre. No te me aguites.",
        "Llevas tres horas sentado. Párate tantito y estírate.",
        "Te están hablando en el chat. Contéstales al tiro.",
        "Eso estuvo bien perro. Respira y otra vez, recio.",
        "Buen stream, Morris. Agradécele a la raza y diles cuándo vuelves.",
    ]]
else:
    QUESTIONS = [
        "(Hora actual: 10:52) Morris dice: Chayo, ¿qué hora es?",
        "Morris dice: Chayo, ¿cómo voy? Llevo tres muertes seguidas.",
        "Morris dice: ¡Ufff, saqué tres de un solo tiro, soy una máquina!",
    ]


async def run(model: str, voice: str):
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip().strip('"'))
    config = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=SYSTEM,
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice))),
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )
    if os.environ.get("NO_THINKING"):  # native-audio models reason before speaking by default
        config.thinking_config = types.ThinkingConfig(thinking_budget=0)
    if os.environ.get("TEMPERATURE"):  # lower = steadier diction, flatter delivery
        config.temperature = float(os.environ["TEMPERATURE"])
    if os.environ.get("SEARCH"):
        config.tools = [types.Tool(google_search=types.GoogleSearch())]
    t = time.time()
    async with client.aio.live.connect(model=model, config=config) as session:
        print(f"[{model} / {voice}] conexión {time.time() - t:.2f}s")
        for i, q in enumerate(QUESTIONS, 1):
            chunks, said, first, usage = [], [], None, None
            t = time.time()
            await session.send_client_content(
                turns=types.Content(role="user", parts=[types.Part(text=q)]), turn_complete=True)
            async for msg in session.receive():
                if msg.data:
                    first = first or time.time() - t
                    chunks.append(msg.data)
                sc = msg.server_content
                if sc and sc.output_transcription and sc.output_transcription.text:
                    said.append(sc.output_transcription.text)
                if msg.usage_metadata:
                    usage = msg.usage_metadata
                if sc and sc.turn_complete:
                    break
            audio = np.frombuffer(b"".join(chunks), dtype=np.int16)
            name = f"{model.split('/')[-1]}_{voice}_{i}.wav"
            sf.write(OUT / name, audio, 24000)
            tok = f"in={usage.prompt_token_count} out={usage.response_token_count}" if usage else ""
            print(f"  #{i} primer audio {first or -1:.2f}s | total {time.time() - t:.2f}s | "
                  f"{len(audio) / 24000:.1f}s audio | {tok} | {''.join(said).strip()}")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    asyncio.run(run(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "Kore"))
