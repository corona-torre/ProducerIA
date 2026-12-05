"""Generate Doña Chayo voice samples with every free local Spanish voice candidate."""
import time
import urllib.request
import wave
from pathlib import Path

import soundfile as sf

MODELS = Path("/models")
OUT = Path("/out")
TEXT = (
    "Ándale mijo, ya estás al aire. Sonríe, que no cuesta. "
    "Mi rey, te están hablando en el chat, no los dejes colgados. "
    "Tres horas sentado, mijo. Párate tantito, que la espalda no perdona."
)

PIPER_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main/es"
PIPER_VOICES = [
    "es_MX/claude/high/es_MX-claude-high",
    "es_AR/daniela/high/es_AR-daniela-high",
    "es_ES/sharvard/medium/es_ES-sharvard-medium",
    "es_ES/mls_9972/low/es_ES-mls_9972-low",
    "es_MX/ald/medium/es_MX-ald-medium",
]
KOKORO_VOICES = ["ef_dora"]


def fetch(url: str, dest: Path):
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(url, dest)


def piper_samples():
    from piper import PiperVoice

    for v in PIPER_VOICES:
        name = v.rsplit("/", 1)[1]
        onnx = MODELS / "piper" / f"{name}.onnx"
        try:
            fetch(f"{PIPER_BASE}/{v}.onnx", onnx)
            fetch(f"{PIPER_BASE}/{v}.onnx.json", onnx.with_suffix(".onnx.json"))
            voice = PiperVoice.load(str(onnx))
            speakers = voice.config.num_speakers or 1
            for spk in range(speakers):
                out = OUT / f"piper_{name}{f'_spk{spk}' if speakers > 1 else ''}.wav"
                t = time.time()
                with wave.open(str(out), "wb") as wf:
                    kwargs = {}
                    if speakers > 1:
                        from piper import SynthesisConfig
                        kwargs["syn_config"] = SynthesisConfig(speaker_id=spk)
                    voice.synthesize_wav(TEXT, wf, **kwargs)
                print(f"OK {out.name} ({time.time() - t:.1f}s)")
        except Exception as e:
            print(f"FAIL piper {name}: {e}")


def kokoro_samples():
    import os
    os.environ.setdefault("HF_HOME", str(MODELS / "hf"))
    from kokoro import KPipeline

    pipe = KPipeline(lang_code="e")
    for v in KOKORO_VOICES:
        for speed in (1.0, 0.9):
            out = OUT / f"kokoro_{v}_speed{speed}.wav"
            try:
                t = time.time()
                audio = [a for _, _, a in pipe(TEXT, voice=v, speed=speed)]
                import numpy as np
                sf.write(out, np.concatenate(audio), 24000)
                print(f"OK {out.name} ({time.time() - t:.1f}s)")
            except Exception as e:
                print(f"FAIL kokoro {v}: {e}")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    piper_samples()
    kokoro_samples()
