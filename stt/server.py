"""Speech-to-text service: faster-whisper on CPU (GPU stays free for the game)."""
import io
import logging
import os
import re
import time

import numpy as np
import soundfile as sf
from fastapi import FastAPI, Request
from faster_whisper import WhisperModel

log = logging.getLogger("uvicorn.error")
MODEL = os.environ.get("WHISPER_MODEL", "small")
THREADS = int(os.environ.get("WHISPER_THREADS", "4"))
# No vocabulary prompt by default: on noise Whisper echoed the word list back
# ("Chayo, Morris, stream, Twitch…"), which faked wake words.
PROMPT = os.environ.get("WHISPER_PROMPT") or None
# A single hotword biases recognition of the wake word without the long list that got echoed
HOTWORDS = os.environ.get("WHISPER_HOTWORDS", "Chayo") or None

# Phrases Whisper invents on noise (learned from YouTube subtitles)
HALLUCINATION = re.compile(
    r"suscr[ií]bete|gracias por ver|subt[ií]tulos|amara\.org|like y suscr|nos vemos en el pr[oó]ximo",
    re.IGNORECASE,
)

app = FastAPI(title="STT")
# GPU first (~0.6 GB VRAM, ~10x faster, frees 4 CPU threads for the game/OBS); CPU if the
# GPU is missing or fails. WHISPER_DEVICE=cpu forces the old behavior.
DEVICE = os.environ.get("WHISPER_DEVICE", "auto")


def load_model():
    if DEVICE in ("auto", "cuda"):
        try:
            m = WhisperModel(MODEL, device="cuda", compute_type="int8_float16",
                             download_root="/models/whisper")
            m.transcribe(np.zeros(16000, dtype="float32"), language="es")  # fail now, not mid-stream
            log.info("Whisper %s en GPU", MODEL)
            return m, "cuda"
        except Exception as e:
            log.warning("GPU no disponible para Whisper (%s); uso CPU", e)
    return WhisperModel(MODEL, device="cpu", compute_type="int8", cpu_threads=THREADS,
                        download_root="/models/whisper"), "cpu"


model, device = load_model()


@app.get("/health")
def health():
    return {"model": MODEL, "threads": THREADS, "device": device}


@app.post("/transcribe")
async def transcribe(request: Request):
    audio, sr = sf.read(io.BytesIO(await request.body()), dtype="float32")
    t = time.time()
    segments, _ = model.transcribe(
        audio, language="es", beam_size=2, initial_prompt=PROMPT, hotwords=HOTWORDS,
        condition_on_previous_text=False, vad_filter=False,
        # One pass only: the default retries up to 6 temperatures on noisy/silent audio
        # (measured 5.3 s -> 1.3 s on CPU, 3.3 s -> 0.6 s on GPU per 7 s of stream audio)
        temperature=0.0,
    )
    # compression_ratio: drops hallucinated loops the retries used to fix
    kept = [s for s in segments
            if s.no_speech_prob < 0.6 and s.avg_logprob > -1.0 and s.compression_ratio < 2.4]
    text = " ".join(s.text.strip() for s in kept).strip()
    # Hotword echo on noise: a lone "Chayo" with nothing else is not a real call
    if re.fullmatch(r"\W*chayo\W*", text, re.IGNORECASE):
        log.info("STT descartado (solo la palabra clave): %s", text)
        text = ""
    # Loops on noise: "Espera, Espera, Espera, Espera, Espera, Espera" -> one (6+ only:
    # "no, no, no, no, no" is real speech)
    text = re.sub(r"\b(\w+)(?:[\s,.]+\1\b){5,}", r"\1", text, flags=re.IGNORECASE)
    if HALLUCINATION.search(text) and len(text.split()) <= 6:
        log.info("STT descartado (alucinación típica): %s", text)
        text = ""
    elapsed = time.time() - t
    log.info("STT %.2fs (audio %.1fs): %s", elapsed, len(audio) / sr, text)
    return {"text": text, "audio_s": round(len(audio) / sr, 2), "elapsed_s": round(elapsed, 2)}
