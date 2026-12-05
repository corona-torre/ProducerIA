"""Doña Chayo voice service: Qwen3-TTS Base with a fixed cloned voice, model kept resident."""
import io
import logging
import os
import threading
import time
from pathlib import Path

import soundfile as sf
import torch
from fastapi import FastAPI
from fastapi.responses import Response
from pydantic import BaseModel
from qwen_tts import Qwen3TTSModel

log = logging.getLogger("uvicorn.error")
VOICE_DIR = Path(os.environ.get("VOICE_DIR", "/voice"))
MODEL = os.environ.get("MODEL", "Qwen/Qwen3-TTS-12Hz-1.7B-Base")

app = FastAPI(title="Doña Chayo voice")
lock = threading.Lock()
state: dict = {}


@app.on_event("startup")
def load():
    t = time.time()
    model = Qwen3TTSModel.from_pretrained(
        MODEL, device_map="cuda:0", dtype=torch.bfloat16, attn_implementation="sdpa"
    )
    prompt = model.create_voice_clone_prompt(
        ref_audio=str(VOICE_DIR / "ref.wav"),
        ref_text=(VOICE_DIR / "ref.txt").read_text(encoding="utf-8").strip(),
    )
    # Warm-up: first call is slow (kernel setup)
    model.generate_voice_clone(text="Hola.", language="Spanish", voice_clone_prompt=prompt)
    state.update(model=model, prompt=prompt)
    log.info("Voz lista en %.1fs (VRAM %.2f GB)", time.time() - t,
             torch.cuda.max_memory_allocated() / 2**30)


class Say(BaseModel):
    text: str


@app.get("/health")
def health():
    return {"ready": "model" in state}


@app.post("/tts")
def tts(req: Say):
    with lock:  # one generation at a time on the GPU
        t = time.time()
        wavs, sr = state["model"].generate_voice_clone(
            text=req.text, language="Spanish", voice_clone_prompt=state["prompt"]
        )
        log.info("TTS %.2fs: %s", time.time() - t, req.text)
    buf = io.BytesIO()
    sf.write(buf, wavs[0], sr, format="WAV")
    return Response(buf.getvalue(), media_type="audio/wav")
