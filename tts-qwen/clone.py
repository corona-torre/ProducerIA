"""Qwen3-TTS Base: clone a designed reference voice and speak new lines with it."""
import json
import os
import time
from pathlib import Path

import soundfile as sf
import torch
from qwen_tts import Qwen3TTSModel

OUT = Path("/out")
REF_AUDIO = os.environ["REF_AUDIO"]
REF_TEXT = os.environ["REF_TEXT"]
LINES = json.loads(Path(os.environ["LINES_FILE"]).read_text(encoding="utf-8"))
TAKES = int(os.environ.get("TAKES", "2"))


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    t = time.time()
    model = Qwen3TTSModel.from_pretrained(
        "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
        device_map="cuda:0",
        dtype=torch.bfloat16,
        attn_implementation="sdpa",
    )
    print(f"model loaded {time.time() - t:.1f}s")
    for mode, xvec in (("clon_completo", False), ("clon_timbre", True)):
        prompt = model.create_voice_clone_prompt(
            ref_audio=REF_AUDIO, ref_text=REF_TEXT, x_vector_only_mode=xvec
        )
        for take in range(1, TAKES + 1):
            t = time.time()
            wavs, sr = model.generate_voice_clone(
                text=LINES, language=["Spanish"] * len(LINES), voice_clone_prompt=prompt
            )
            import numpy as np
            gap = np.zeros(int(sr * 0.6), dtype=wavs[0].dtype)
            audio = np.concatenate([x for w in wavs for x in (w, gap)])
            out = OUT / f"{mode}_take{take}.wav"
            sf.write(out, audio, sr)
            print(f"OK {out.name} audio={len(audio) / sr:.1f}s gen={time.time() - t:.1f}s")
    print(f"peak VRAM {torch.cuda.max_memory_allocated() / 2**30:.2f} GB")


if __name__ == "__main__":
    main()
