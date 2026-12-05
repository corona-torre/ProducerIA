"""Live-latency benchmark: model loaded once, short fresh lines generated one by one."""
import os
import time
from pathlib import Path

import soundfile as sf
import torch
from qwen_tts import Qwen3TTSModel

OUT = Path("/out")
MODEL = os.environ.get("MODEL", "Qwen/Qwen3-TTS-12Hz-0.6B-Base")
REF_AUDIO = os.environ["REF_AUDIO"]
REF_TEXT = os.environ["REF_TEXT"]
LINES = [
    "Mijo, ya llevas una hora. Toma agua.",
    "Te preguntaron qué arma usas. Contéstales.",
    "Otra vez muerto. Ni modo, levántate.",
    "Llegó alguien nuevo al chat. Salúdalo.",
    "Se está trabando el internet. Tranquilo.",
    "Muy bien, mi rey. Así se hace.",
]


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    tag = MODEL.split("-")[-2]  # 0.6B / 1.7B
    t = time.time()
    model = Qwen3TTSModel.from_pretrained(
        MODEL, device_map="cuda:0", dtype=torch.bfloat16, attn_implementation="sdpa"
    )
    prompt = model.create_voice_clone_prompt(ref_audio=REF_AUDIO, ref_text=REF_TEXT)
    print(f"[{tag}] load+prompt {time.time() - t:.1f}s")

    # Warm-up (first call compiles kernels; not representative)
    model.generate_voice_clone(text="Hola.", language="Spanish", voice_clone_prompt=prompt)

    results = []
    for i, line in enumerate(LINES, 1):
        torch.cuda.synchronize()
        t = time.time()
        wavs, sr = model.generate_voice_clone(text=line, language="Spanish", voice_clone_prompt=prompt)
        torch.cuda.synchronize()
        gen = time.time() - t
        dur = len(wavs[0]) / sr
        sf.write(OUT / f"bench_{tag}_{i}.wav", wavs[0], sr)
        results.append((gen, dur))
        print(f"[{tag}] #{i} gen={gen:.2f}s audio={dur:.2f}s rtf={gen / dur:.2f}  '{line}'")
    avg = sum(g for g, _ in results) / len(results)
    print(f"[{tag}] AVG gen={avg:.2f}s  MAX gen={max(g for g, _ in results):.2f}s  "
          f"peak VRAM={torch.cuda.max_memory_allocated() / 2**30:.2f} GB")


if __name__ == "__main__":
    main()
