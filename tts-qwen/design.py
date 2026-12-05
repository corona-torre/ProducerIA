"""Qwen3-TTS VoiceDesign test: generate Doña Chayo candidates from text descriptions."""
import time
from pathlib import Path

import soundfile as sf
import torch
from qwen_tts import Qwen3TTSModel

OUT = Path("/out")
TEXT = (
    "Ándale mijo, ya estás al aire. Sonríe, que no cuesta. "
    "Mi rey, te están hablando en el chat, no los dejes colgados. "
    "Tres horas sentado, mijo. Párate tantito, que la espalda no perdona."
)

DESIGNS = {
    "es_calida": "Voz de señora mexicana de unos 55 años, de la Ciudad de México. Acento mexicano "
                 "marcado y natural. Voz cálida, un poco rasposa, tono maternal pero firme. "
                 "Habla con ritmo pausado y con cariño, como regañando de broma.",
    "es_firme": "Señora mexicana madura, acento chilango, voz grave y segura. Directa, algo "
                "sarcástica pero cariñosa. Habla rápido y con mucha personalidad.",
    "en_warm": "A warm Mexican woman in her mid fifties from Mexico City speaking Latin American "
               "Spanish with a strong, natural Mexican accent. Slightly raspy, motherly but firm, "
               "relaxed pace, affectionate teasing tone.",
    "en_sassy": "Middle-aged Mexican lady, Mexico City accent, low and confident voice, playful "
                "sarcasm, caring underneath, lively conversational rhythm.",
}


def main():
    import json
    import os

    OUT.mkdir(parents=True, exist_ok=True)
    designs = DESIGNS
    custom = OUT / "designs.json"
    if custom.exists():
        designs = json.loads(custom.read_text(encoding="utf-8"))
    takes = int(os.environ.get("TAKES", "2"))
    text = os.environ.get("TEXT", TEXT)
    t = time.time()
    model = Qwen3TTSModel.from_pretrained(
        "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
        device_map="cuda:0",
        dtype=torch.bfloat16,
        attn_implementation="sdpa",
    )
    print(f"model loaded {time.time() - t:.1f}s")
    for name, instruct in designs.items():
        for take in range(1, takes + 1):
            t = time.time()
            wavs, sr = model.generate_voice_design(text=text, language="Spanish", instruct=instruct)
            out = OUT / f"qwen_{name}_take{take}.wav"
            sf.write(out, wavs[0], sr)
            dur = len(wavs[0]) / sr
            print(f"OK {out.name} audio={dur:.1f}s gen={time.time() - t:.1f}s")
    print(f"peak VRAM {torch.cuda.max_memory_allocated() / 2**30:.2f} GB")


if __name__ == "__main__":
    main()
