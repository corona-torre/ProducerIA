"""A/B naturalness test: written vs spoken text, default vs higher sampling temperature."""
import os
import time
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from qwen_tts import Qwen3TTSModel

OUT = Path("/out")
REF_AUDIO = os.environ["REF_AUDIO"]
REF_TEXT = os.environ["REF_TEXT"]

TEXTS = {
    "libro": [
        "Mijo, ya llevas una hora. Toma agua.",
        "Otra vez muerto. Ni modo, levántate.",
        "Te están hablando en el chat. Contéstales.",
    ],
    "hablado": [
        "Ay, mijo… ¿ya viste? Una hora ahí sentado, eh. Agua. ¡Agua!",
        "No, no, no… ¿otra vez? Ja. Bueno, ni modo, órale, levántate.",
        "Oye, oye… te están hablando en el chat, ¿eh? Contéstales, no seas así.",
    ],
}
SAMPLING = {
    "normal": {},
    "suelta": {"do_sample": True, "temperature": 1.0, "top_p": 0.95},
}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    model = Qwen3TTSModel.from_pretrained(
        "Qwen/Qwen3-TTS-12Hz-1.7B-Base", device_map="cuda:0",
        dtype=torch.bfloat16, attn_implementation="sdpa",
    )
    prompt = model.create_voice_clone_prompt(ref_audio=REF_AUDIO, ref_text=REF_TEXT)
    for tname, lines in TEXTS.items():
        for sname, kw in SAMPLING.items():
            t = time.time()
            wavs, sr = model.generate_voice_clone(
                text=lines, language=["Spanish"] * len(lines), voice_clone_prompt=prompt, **kw
            )
            gap = np.zeros(int(sr * 0.7), dtype=wavs[0].dtype)
            audio = np.concatenate([x for w in wavs for x in (w, gap)])
            out = OUT / f"{tname}_{sname}.wav"
            sf.write(out, audio, sr)
            print(f"OK {out.name} gen={time.time() - t:.1f}s")


if __name__ == "__main__":
    main()
