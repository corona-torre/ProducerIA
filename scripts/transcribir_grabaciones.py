"""Transcribe Morris' mic track from past OBS recordings (off-stream, GPU) -> data/transcripciones.

Runs inside the stt image (faster-whisper + CUDA):
  docker run --rm --gpus all -e TZ=America/Mexico_City -v V:/OBS:/rec:ro -v V:/AI/models:/models \
    -v <proyecto>/data:/data -v <proyecto>/scripts:/scripts produceria-stt python /scripts/transcribir_grabaciones.py
Mic = 2nd audio track (OBS tracks: Mix, Micrófono Solo, Escritorio, Spotify); single-track files
(downloaded VODs) use their only track. Already transcribed files are skipped.
"""
import json
import os
import urllib.request
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import av
import numpy as np
from faster_whisper import WhisperModel

REC, OUT = Path("/rec"), Path("/data/transcripciones")
CHUNK_S = 600
NAME = re.compile(r"(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-(\d{2})")
REPEAT = re.compile(r"\b(\w+)(?:[\s,.]+\1\b){5,}", re.I)
HALLUCINATION = re.compile(r"suscr[ií]bete|gracias por ver|subt[ií]tulos|amara\.org", re.I)


def chunks(path: Path):
    """(offset_s, 16 kHz mono float32) blocks of CHUNK_S from the mic track."""
    c = av.open(str(path))
    streams = c.streams.audio
    stream = streams[1] if len(streams) > 1 else streams[0]
    res = av.AudioResampler(format="flt", layout="mono", rate=16000)
    buf, offset = [], 0.0
    for frame in c.decode(stream):
        for f in res.resample(frame):
            buf.append(f.to_ndarray().reshape(-1))
        if sum(len(b) for b in buf) >= CHUNK_S * 16000:
            audio = np.concatenate(buf)
            yield offset, audio
            offset += len(audio) / 16000
            buf = []
    if buf:
        yield offset, np.concatenate(buf)


LIVE_URL = os.environ.get("LIVE_URL", "http://host.docker.internal:8765/listening")


def live() -> bool:
    """Stop if Morris goes live: the GPU and CPU are his while streaming."""
    try:
        with urllib.request.urlopen(LIVE_URL, timeout=3) as r:
            return bool(json.load(r).get("listening"))
    except Exception:
        return False


def db(audio, sr=16000, a=0.0, b=0.0) -> float:
    seg = audio[int(a * sr):int(b * sr)]
    if not len(seg):
        return -90.0
    return round(float(20 * np.log10(np.sqrt(np.mean(seg ** 2)) + 1e-9)), 1)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    model = WhisperModel("small", device="cuda", compute_type="int8_float16", download_root="/models/whisper")
    files = sorted(p for p in REC.glob("*.mp4") if NAME.search(p.name))
    if os.environ.get("RECENT_DAYS"):  # automatic run after a stream: don't chew old backlog
        cutoff = time.time() - float(os.environ["RECENT_DAYS"]) * 86400
        files = [p for p in files if p.stat().st_mtime >= cutoff]
    only = set(sys.argv[1:])
    for path in files:
        if only and path.stem not in only:
            continue
        out = OUT / f"{path.stem}.jsonl"
        if out.exists():
            print(f"{path.name}: ya transcrito"); continue
        m = NAME.search(path.name)
        t0 = datetime.strptime(" ".join(m.groups()), "%Y-%m-%d %H %M %S").timestamp()
        started, lines = time.time(), []
        try:
            for offset, audio in chunks(path):
                if live():
                    print(f"{path.name}: al aire, me detengo (se retoma después)", flush=True)
                    sys.exit(3)
                segs, _ = model.transcribe(audio, language="es", beam_size=2, temperature=0.0,
                                           condition_on_previous_text=False, vad_filter=True,
                                           vad_parameters={"min_silence_duration_ms": 700})
                for s in segs:
                    text = REPEAT.sub(r"\1", s.text.strip())
                    if (not text or s.no_speech_prob > 0.6 or s.avg_logprob < -1.0
                            or s.compression_ratio > 2.4 or (HALLUCINATION.search(text) and len(text.split()) <= 6)):
                        continue
                    lines.append({"text": text, "start": round(t0 + offset + s.start, 2),
                                  "end": round(t0 + offset + s.end, 2), "db": db(audio, 16000, s.start, s.end)})
                print(f"  {path.name}: {(offset + len(audio) / 16000) / 60:.0f} min, {len(lines)} frases", flush=True)
        except Exception as e:  # a truncated file still gives what was decoded
            print(f"  {path.name}: se cortó ({e})", flush=True)
        tmp = out.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(l, ensure_ascii=False) + "\n" for l in lines), encoding="utf-8")
        tmp.rename(out)
        print(f"{path.name}: {len(lines)} frases en {(time.time() - started) / 60:.1f} min", flush=True)


if __name__ == "__main__":
    main()
