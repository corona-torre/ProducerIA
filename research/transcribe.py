"""Transcribe every audio file in /audio to /out/<name>.txt with [mm:ss] timestamps (GPU)."""
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from faster_whisper import WhisperModel


def load_audio(path: Path) -> np.ndarray:
    """Decode with ffmpeg (faster-whisper's PyAV path broke with newer `av` releases)."""
    raw = subprocess.run(["ffmpeg", "-nostdin", "-i", str(path), "-f", "f32le", "-ac", "1",
                          "-ar", "16000", "-loglevel", "error", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32)

model = WhisperModel(sys.argv[1] if len(sys.argv) > 1 else "large-v3-turbo", device="cuda",
                     compute_type="float16", download_root="/models/whisper")
out = Path("/out")
out.mkdir(parents=True, exist_ok=True)
for f in sorted(Path("/audio").glob("*.*")):
    dest = out / (f.stem + ".txt")
    if dest.exists():
        continue
    t = time.time()
    segments, _ = model.transcribe(load_audio(f), language="es", vad_filter=True, beam_size=5)
    lines = [f"[{int(s.start // 60):02d}:{int(s.start % 60):02d}] {s.text.strip()}" for s in segments]
    dest.write_text("\n".join(lines), encoding="utf-8")
    print(f"OK {f.name}: {len(lines)} líneas en {time.time() - t:.0f}s", flush=True)
