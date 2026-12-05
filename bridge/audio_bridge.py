"""Host audio bridge (Windows): containers cannot reach audio devices, so this process:

- Listener: captures the presenter's mic, cuts utterances with VAD, sends them to the STT
  service and forwards the text to the controller.
- Player: polls the controller for Doña Chayo audio and plays it on the headset only,
  waiting until the presenter stops talking. Never plays to the default device or
  Voicemeeter, so the voice cannot leak into the stream.
"""
import argparse
import io
import json
import queue
import re
import shutil
import sys
import threading
import time
import urllib.error
from collections import deque
from datetime import datetime
from pathlib import Path
import urllib.request

import numpy as np
import sounddevice as sd
import soundfile as sf
import webrtcvad

FORBIDDEN = ("voicemeeter", "vb-audio", "cable")
VAD_SR = 16000
FRAME_MS = 30
FRAME = VAD_SR * FRAME_MS // 1000


def wasapi_device(name: str, kind: str) -> dict:
    wasapi = next(i for i, h in enumerate(sd.query_hostapis()) if "WASAPI" in h["name"])
    key = "max_output_channels" if kind == "output" else "max_input_channels"
    for i, d in enumerate(sd.query_devices()):
        if d["hostapi"] == wasapi and d[key] > 0 and name.lower() in d["name"].lower():
            if kind == "output" and any(f in d["name"].lower() for f in FORBIDDEN):
                sys.exit(f"Dispositivo prohibido (se filtraría al stream): {d['name']}")
            return {"index": i, **d}
    sys.exit(f"No encontré {kind} WASAPI que contenga '{name}'. Usa --list.")


def resample(audio: np.ndarray, sr: int, target: int) -> np.ndarray:
    if sr == target:
        return audio.astype(np.float32)
    n = int(len(audio) * target / sr)
    x = np.linspace(0, len(audio) - 1, n)
    return np.interp(x, np.arange(len(audio)), audio).astype(np.float32)


def post_json(url: str, payload: dict, timeout: float = 5):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


class Listener:
    """Mic -> VAD utterances -> STT -> controller /heard."""

    def __init__(self, dev: dict, args):
        self.dev, self.args = dev, args
        self.vad = webrtcvad.Vad(args.vad_level)
        self.speaking = threading.Event()
        self.deaf_until = 0.0  # ignore the mic while Chayo plays (headset bleed)
        self.enabled = threading.Event()  # controller says: streaming/recording (or forced on)
        self.last_voice = 0.0
        self.raw: queue.Queue[np.ndarray] = queue.Queue()
        self.utterances: queue.Queue[tuple[np.ndarray, float, float]] = queue.Queue()

    def start(self):
        sr = int(self.dev["default_samplerate"])
        self.stream = sd.InputStream(device=self.dev["index"], samplerate=sr, channels=1,
                                     dtype="float32", blocksize=sr // 10,
                                     callback=lambda d, *_: self.raw.put(d[:, 0].copy()))
        self.stream.start()
        threading.Thread(target=self._segment, args=(sr,), daemon=True).start()
        threading.Thread(target=self._transcribe, daemon=True).start()
        threading.Thread(target=self._watch_enabled, daemon=True).start()

    def _watch_enabled(self):
        """Only listen while the controller says so (OBS streaming/recording, or forced)."""
        last = None
        while True:
            try:
                with urllib.request.urlopen(f"{self.args.controller}/listening", timeout=5) as r:
                    res = json.load(r)
                on = res["listening"]
            except Exception:
                on, res = False, {"reason": "controlador no disponible"}
            if on != last:
                print(f"[escucha] {'ACTIVA' if on else 'apagada'}: {res['reason']}")
                last = on
            if on:
                self.enabled.set()
            else:
                self.enabled.clear()
                self.drop_pending()
            time.sleep(2)

    def _segment(self, sr: int):
        buf = np.zeros(0, np.float32)
        voiced: list[np.ndarray] = []
        # VAD needs a few frames to fire; without pre-roll the first word ("Chayo…") was lost
        preroll: deque[np.ndarray] = deque(maxlen=self.args.preroll_ms // FRAME_MS)
        start = 0.0
        silence_frames = 0
        end_frames = self.args.silence_ms // FRAME_MS
        while True:
            buf = np.concatenate([buf, resample(self.raw.get(), sr, VAD_SR)])
            while len(buf) >= FRAME:
                frame, buf = buf[:FRAME], buf[FRAME:]
                pcm = (np.clip(frame, -1, 1) * 32767).astype(np.int16).tobytes()
                now = time.time()
                if not self.enabled.is_set() or now < self.deaf_until:
                    voiced, silence_frames = [], 0
                    preroll.clear()
                    self.speaking.clear()
                    continue
                is_speech = self.vad.is_speech(pcm, VAD_SR)
                if not voiced and not is_speech:
                    preroll.append(frame)
                    continue
                if is_speech:
                    if not voiced:
                        start = now - len(preroll) * FRAME_MS / 1000
                        voiced.extend(preroll)
                        preroll.clear()
                    self.speaking.set()
                    self.last_voice = now
                    silence_frames = 0
                    voiced.append(frame)
                elif voiced:
                    voiced.append(frame)
                    silence_frames += 1
                    too_long = len(voiced) * FRAME_MS / 1000 > self.args.max_utterance_s
                    if silence_frames >= end_frames or too_long:
                        audio = np.concatenate(voiced)
                        speech_s = (len(voiced) - silence_frames) * FRAME_MS / 1000 - self.args.preroll_ms / 1000
                        if speech_s >= self.args.min_speech_s:
                            self.utterances.put((audio, start, now))
                        voiced, silence_frames = [], 0
                        self.speaking.clear()

    def _transcribe(self):
        while True:
            audio, start, end = self.utterances.get()
            # Far/background voices (another person, TV) reach the mic very quietly; Morris
            # talking into the ZOOM P4 is ~10-100x louder. Drop them before transcribing.
            loud = float(np.sqrt(np.mean(np.square(audio)))) if len(audio) else 0.0
            if loud < self.args.min_rms:
                print(f"[oído] descartado por bajo volumen ({loud:.4f})")
                continue
            buf = io.BytesIO()
            sf.write(buf, audio, VAD_SR, format="WAV")
            try:
                req = urllib.request.Request(f"{self.args.stt}/transcribe", data=buf.getvalue(),
                                             headers={"Content-Type": "audio/wav"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    res = json.load(r)
                text = res["text"]
                print(f"[oído {res['elapsed_s']}s] {text}")
                if text:
                    rms = float(np.sqrt(np.mean(np.square(audio)))) if len(audio) else None
                    post_json(f"{self.args.controller}/heard",
                              {"text": text, "start": start, "end": end, "rms": rms})
            except Exception as e:
                print(f"[stt] error: {e}")

    def drop_pending(self):
        """Discard utterances captured right before listening was turned off."""
        while not self.utterances.empty():
            self.utterances.get_nowait()

    def quiet_for(self) -> float:
        return 0.0 if self.speaking.is_set() else time.time() - self.last_voice


def foreground_window() -> tuple[str, str, str, bool]:
    """(title, exe name, exe full path, fullscreen) of the foreground window, via Win32."""
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    hwnd = user32.GetForegroundWindow()
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    exe, full = "", ""
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if handle:
        size = wintypes.DWORD(260)
        path = ctypes.create_unicode_buffer(260)
        if kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            full = path.value
            exe = full.rsplit("\\", 1)[-1]
        kernel32.CloseHandle(handle)
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    # covers the whole screen AND has no title bar (a maximized browser/editor has one)
    no_caption = (user32.GetWindowLongW(hwnd, -16) & 0x00C00000) != 0x00C00000
    fullscreen = no_caption and rect.left <= 0 and rect.top <= 0 and rect.right >= sw and rect.bottom >= sh
    return buf.value, exe, full, fullscreen


def watch_game(controller: str, every_s: float = 15):
    """Report the foreground window so the controller can tell which game is being played."""
    last = None
    while True:
        try:
            title, exe, full, fs = foreground_window()
            if title:
                payload = json.dumps({"title": title, "exe": exe, "path": full, "fullscreen": fs}).encode()
                req = urllib.request.Request(f"{controller}/context/window", data=payload,
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=5) as r:
                    game = json.load(r).get("game")
                if game != last:
                    print(f"[juego] {game or 'ninguno detectado'}")
                    last = game
        except Exception:
            pass
        time.sleep(every_s)


def ram_gb() -> tuple[float, float]:
    """(free, total) physical RAM in GB, from GlobalMemoryStatusEx (no psutil needed)."""
    import ctypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    m = MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(m)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.ullAvailPhys / 2**30, m.ullTotalPhys / 2**30


REC_NAME = re.compile(r"(\d{4}-\d{2}-\d{2})[ _](\d{2})-(\d{2})-(\d{2})")


def recording_rate(folder: Path, sessions: int = 6) -> list[float]:
    """GB per hour of the latest long recordings (start from the OBS file name, end = last write)."""
    rates = []
    files = sorted((p for p in folder.glob("*") if p.suffix.lower() in (".mp4", ".mkv", ".mov", ".flv")),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    for p in files:
        m = REC_NAME.search(p.name)
        if not m:
            continue
        start = datetime.strptime(" ".join(m.groups()), "%Y-%m-%d %H %M %S").timestamp()
        st = p.stat()
        hours = (st.st_mtime - start) / 3600
        if 0.5 <= hours <= 12:  # short tests and odd names would distort the average
            rates.append(round(st.st_size / 2**30 / hours, 1))
        if len(rates) >= sessions:
            break
    return rates


def watch_stream_end(controller: str, wait_s: float = 180):
    """When a stream/recording ends (and stays ended for 3 min), run the post-stream report
    hidden: transcribe on GPU, objective report, memory. It stops itself if he goes live again."""
    import subprocess
    script = Path(__file__).resolve().parent.parent / "scripts" / "post_stream.py"
    was_on, ended = False, None
    while True:
        try:
            with urllib.request.urlopen(f"{controller}/listening", timeout=5) as r:
                on = json.load(r)["listening"]
            if was_on and not on:
                ended = time.time()
            if on:
                ended = None
            if ended and time.time() - ended >= wait_s:
                ended = None
                subprocess.Popen([sys.executable, str(script)], creationflags=0x08000000,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 cwd=str(script.parent.parent))
                print("[reporte] stream terminado: preparando reporte en segundo plano")
            was_on = on
        except Exception:
            pass
        time.sleep(20)


def report_host(controller: str, every_s: float = 30):
    """Free RAM and recording-disk space for the escaleta pre-stream check (containers can't see them)."""
    record_dir = ""
    while True:
        try:
            free, total = ram_gb()
            stats = {"ram_free_gb": round(free, 1), "ram_total_gb": round(total, 1)}
            if record_dir and Path(record_dir).exists():
                du = shutil.disk_usage(record_dir)
                stats.update(record_dir=record_dir, disk_free_gb=round(du.free / 2**30, 1),
                             disk_total_gb=round(du.total / 2**30, 1),
                             rates_gb_h=recording_rate(Path(record_dir)))
            reply = post_json(f"{controller}/host/stats", stats)
            record_dir = (reply or {}).get("record_dir") or record_dir
        except Exception:
            pass
        time.sleep(every_s if record_dir else 5)


class Player:
    """Controller /chayo/next -> headset, only when the presenter is quiet."""

    def __init__(self, dev: dict, args, listener: Listener | None):
        self.dev, self.args, self.listener = dev, args, listener

    def play(self, wav: bytes):
        audio, sr = sf.read(io.BytesIO(wav), dtype="float32")
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        target = int(self.dev["default_samplerate"])
        audio = resample(audio, sr, target) * self.args.volume
        out = np.repeat(audio[:, None], min(2, self.dev["max_output_channels"]), axis=1)
        self.wait_for_pause()
        if self.listener:
            self.listener.deaf_until = time.time() + len(audio) / target + 0.4
        sd.play(out, target, device=self.dev["index"], blocking=True)

    def wait_for_pause(self):
        if self.listener:  # wait for a pause, but never hold audio forever
            deadline = time.time() + self.args.max_wait_s
            while self.listener.quiet_for() < self.args.pause_s and time.time() < deadline:
                time.sleep(0.1)

    def play_stream(self, url: str, src_sr: int = 24000):
        """Gemini: play raw PCM16 chunks as they arrive instead of waiting for the full line."""
        self.wait_for_pause()
        target = int(self.dev["default_samplerate"])
        channels = min(2, self.dev["max_output_channels"])
        ratio = target / src_sr
        prev = np.zeros(1, np.float32)  # last sample, keeps interpolation continuous
        # Jitter buffer: audio arriving in bursts sounded choppy when played chunk by chunk
        prebuffer = int(self.args.prebuffer_s * src_sr * 2)  # bytes of PCM16 mono
        with urllib.request.urlopen(url, timeout=15) as r, \
                sd.OutputStream(device=self.dev["index"], samplerate=target, channels=channels,
                                dtype="float32", latency="high") as out:
            pending = b""
            while len(pending) < prebuffer and (chunk := r.read(4800)):
                pending += chunk
            while pending:
                usable = len(pending) - len(pending) % 2
                if not usable:  # a lone odd byte: wait for its pair
                    more = r.read(4800)
                    if not more:
                        break
                    pending += more
                    continue
                pcm = np.frombuffer(pending[:usable], dtype=np.int16).astype(np.float32) / 32768
                pending = pending[usable:]
                seg = np.concatenate([prev, pcm])
                n = int(len(pcm) * ratio)
                x = np.linspace(0, len(seg) - 1, n + 1)[1:]
                audio = np.interp(x, np.arange(len(seg)), seg).astype(np.float32) * self.args.volume
                prev = pcm[-1:]
                if self.listener:
                    self.listener.deaf_until = time.time() + len(audio) / target + 0.6
                out.write(np.repeat(audio[:, None], channels, axis=1))
                pending += r.read(4800)  # b"" at end of stream -> loop ends when drained

    def run(self):
        while True:
            try:
                with urllib.request.urlopen(f"{self.args.controller}/chayo/next", timeout=5) as r:
                    if r.status == 200:
                        body = r.read()
                        if r.headers.get_content_type() == "application/json":
                            item = json.loads(body)
                            age = time.time() - item.get("t", time.time())
                            if age > self.args.max_age_s:  # a late answer is worse than none
                                print(f"[chayo] respuesta descartada por vieja ({age:.0f}s)")
                            else:
                                self.play_stream(item["stream"])
                        else:
                            self.play(body)
                        continue
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                time.sleep(2)  # controller down; retry quietly
            time.sleep(0.3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--controller", default="http://127.0.0.1:8765")
    ap.add_argument("--stt", default="http://127.0.0.1:8767")
    ap.add_argument("--device", default="Astro A50 Voice", help="salida: audífono")
    ap.add_argument("--mic", default="ZOOM P4", help="entrada: micrófono del presentador")
    ap.add_argument("--no-listen", action="store_true")
    ap.add_argument("--volume", type=float, default=0.15, help="volumen de Chayo (1.0 = original, muy fuerte)")
    ap.add_argument("--vad-level", type=int, default=2, choices=range(4))
    ap.add_argument("--silence-ms", type=int, default=700)
    ap.add_argument("--preroll-ms", type=int, default=480, help="audio guardado antes de detectar voz")
    ap.add_argument("--min-speech-s", type=float, default=0.4)
    # Background voices measured 0.0006-0.0036; calibrate once Morris' real level is logged
    ap.add_argument("--min-rms", type=float, default=0.006, help="volumen mínimo (descarta voces lejanas)")
    ap.add_argument("--max-utterance-s", type=float, default=15)
    ap.add_argument("--pause-s", type=float, default=0.8, help="silencio antes de que hable Chayo")
    ap.add_argument("--max-wait-s", type=float, default=20)
    ap.add_argument("--max-age-s", type=float, default=20, help="descartar respuestas más viejas")
    ap.add_argument("--prebuffer-s", type=float, default=0.4, help="audio acumulado antes de sonar")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    if args.list:
        print(sd.query_devices())
        return
    try:  # above the game's normal priority: a saturated CPU must not cut Chayo's mic/audio
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x8000)
    except Exception:
        pass
    out = wasapi_device(args.device, "output")
    listener = None
    if not args.no_listen:
        mic = wasapi_device(args.mic, "input")
        listener = Listener(mic, args)
        listener.start()
        print(f"Escuchando: {mic['name']} @ {int(mic['default_samplerate'])} Hz")
    threading.Thread(target=watch_game, args=(args.controller,), daemon=True).start()
    threading.Thread(target=report_host, args=(args.controller,), daemon=True).start()
    threading.Thread(target=watch_stream_end, args=(args.controller,), daemon=True).start()
    print(f"Chayo -> {out['name']}. Ctrl+C para salir.")
    Player(out, args, listener).run()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
