"""Pre-stream check: disk for the recording, RAM, Chayo's ear, OBS, Gemini and today's escaleta.

The host bridge reports RAM and the recording disk (containers can't see Windows); the
escaleta page shows the checks and Chayo warns out loud when the stream starts with a
problem, and again while recording if the disk is about to run out.
"""
import json
import logging
import threading
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("preflight")

DEFAULT_RATE = 35.0   # GB/h when there are no recordings to measure yet
MARGIN = 1.10         # 10 % extra over the estimate
RAM_WARN, RAM_FAIL = 6.0, 3.0   # GB free (8 GB local LLM + game froze OBS at ~0.3 GB)
STALE_S = 90          # bridge reports every 30 s


class Preflight:
    def __init__(self, obs, escaleta, chayo, gemini_url: str, data_dir: Path):
        self.obs, self.escaleta, self.chayo, self.gemini_url = obs, escaleta, chayo, gemini_url
        self._dir_file = data_dir / "record_dir.txt"
        self.host: dict = {}
        self.host_t = 0.0
        self._record_dir: tuple[float, str] = (0.0, "")
        self._was_live = False
        self._disk_warned: set[int] = set()
        self._ram_warned = 0.0
        threading.Thread(target=self._loop, daemon=True).start()

    # --- data from the host bridge ---
    def on_host(self, stats: dict) -> dict:
        self.host, self.host_t = stats, time.time()
        return {"record_dir": self.record_dir()}

    def record_dir(self) -> str:
        """OBS's recording folder; the last one is remembered so the check works with OBS closed."""
        t, path = self._record_dir
        if time.time() - t > 300 or not path:
            try:
                path = self.obs.call("get_record_directory").record_directory
                self._record_dir = (time.time(), path)
                if path and path != self._saved_dir():
                    self._dir_file.write_text(path, encoding="utf-8")
            except Exception:
                path = path or self._saved_dir()
        return path

    def _saved_dir(self) -> str:
        try:
            return self._dir_file.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def hours(self) -> float:
        return float((self.escaleta.plan or {}).get("horas") or 5)

    def rate(self) -> float:
        rates = self.host.get("rates_gb_h") or []
        return max(rates) if rates else DEFAULT_RATE  # the heaviest recent stream, to be safe

    def disk(self) -> dict:
        hours, rate = self.hours(), self.rate()
        need = round(hours * rate * MARGIN)
        free = self.host.get("disk_free_gb")
        return {"horas": hours, "gb_h": rate, "medido": bool(self.host.get("rates_gb_h")),
                "necesita_gb": need, "libre_gb": free, "carpeta": self.host.get("record_dir"),
                "alcanza_h": round(free / rate, 1) if free is not None else None}

    # --- checks ---
    def checks(self) -> list[dict]:
        out = []

        def add(key, label, status, detail):
            out.append({"id": key, "label": label, "status": status, "detail": detail})

        bridge_ok = time.time() - self.host_t < STALE_S
        add("chayo", "Chayo (oído y voz)", "ok" if bridge_ok else "fail",
            "Funcionando." if bridge_ok else
            "No está abierta. Doble clic en «Iniciar Chayo» del escritorio.")

        d = self.disk()
        if not bridge_ok or d["libre_gb"] is None:
            add("disco", "Disco de grabación", "warn", "Sin datos (abre a Chayo para medirlo).")
        else:
            base = (f"Libre {d['libre_gb']:g} GB en {d['carpeta']}. Para {d['horas']:g} h necesitas "
                    f"~{d['necesita_gb']} GB ({d['gb_h']:g} GB/h"
                    + (" según tus grabaciones" if d["medido"] else " estimado") + ", +10 %). "
                    f"Te alcanza para ~{d['alcanza_h']:g} h.")
            status = ("ok" if d["libre_gb"] >= d["necesita_gb"] else
                      "warn" if d["libre_gb"] >= d["necesita_gb"] / MARGIN * 0.75 else "fail")
            add("disco", "Disco de grabación", status,
                base + ("" if status == "ok" else " Libera espacio antes de salir."))

        ram = self.host.get("ram_free_gb")
        if not bridge_ok or ram is None:
            add("ram", "Memoria RAM", "warn", "Sin datos.")
        else:
            status = "ok" if ram >= RAM_WARN else "warn" if ram >= RAM_FAIL else "fail"
            add("ram", "Memoria RAM", status,
                f"Libre {ram:g} de {self.host.get('ram_total_gb', 0):g} GB."
                + ("" if status == "ok" else
                   " Cierra navegador, launchers y apps que no uses (con el juego abierto baja más)."))

        try:
            self.obs.call("get_version")
            add("obs", "OBS", "ok", "Conectado.")
        except Exception:
            add("obs", "OBS", "fail", "No conectado. Abre OBS.")

        try:
            with urllib.request.urlopen(f"{self.gemini_url}/health", timeout=3) as r:
                h = json.load(r)
            spent, budget = h.get("month_usd", 0), h.get("budget") or 0
            low = budget and spent >= budget * 0.8
            add("gemini", "Respuestas de Chayo (Gemini)", "warn" if low else "ok",
                f"Gastado este mes ${spent:.2f} de ${budget:g}."
                + (" Casi llegas al tope: Chayo dejará de responder." if low else ""))
        except Exception as e:
            add("gemini", "Respuestas de Chayo (Gemini)", "fail", f"No responde ({e}).")

        today = time.strftime("%Y-%m-%d")
        plan = self.escaleta.plan or {}
        if plan.get("fecha") == today:
            add("escaleta", "Escaleta de hoy", "ok",
                f"{plan.get('titulo_stream') or plan.get('juego') or 'Lista'} · {self.hours():g} h.")
        else:
            add("escaleta", "Escaleta de hoy", "warn",
                "No hay escaleta de hoy. Prepárala arriba o dile «Chayo, escaleta de …».")
        return out

    def summary(self) -> dict:
        checks = self.checks()
        worst = ("fail" if any(c["status"] == "fail" for c in checks) else
                 "warn" if any(c["status"] == "warn" for c in checks) else "ok")
        return {"estado": worst, "checks": checks, "disco": self.disk(), "host": self.host}

    # --- spoken warnings ---
    def _loop(self):
        while True:
            time.sleep(15)
            try:
                self._tick()
            except Exception as e:
                log.warning("Chequeo falló: %s", e)

    def _tick(self):
        try:
            tc = self.obs.call("get_stream_status").output_active
            rec = self.obs.call("get_record_status").output_active
        except Exception:
            return
        if tc and not self._was_live:  # going live: say what's wrong, once
            self._disk_warned.clear()
            bad = [c for c in self.checks() if c["status"] == "fail" and c["id"] != "chayo"]
            if bad:
                self.chayo.say(self.chayo.line("aviso_al_aire", "Ojo Morris, revisa el chequeo.")
                               + " Falla: " + ", ".join(c["label"].lower() for c in bad) + ".")
        self._was_live = bool(tc)
        fresh = time.time() - self.host_t < STALE_S
        d = self.disk()
        if rec and d["alcanza_h"] is not None and fresh:
            mins = d["alcanza_h"] * 60
            for limit in (45, 15):
                if mins <= limit and limit not in self._disk_warned:
                    self._disk_warned.add(limit)
                    self.chayo.say(self.chayo.line(
                        "aviso_disco", "Morris, al disco le quedan como {min} de grabación.",
                        min=f"{max(int(mins), 1)} minutos"))
                    break
        # Live and RAM almost gone (that froze OBS and killed Chayo on 2026-10-08): warn, 10 min apart
        ram = self.host.get("ram_free_gb")
        if (tc or rec) and fresh and ram is not None and ram < RAM_FAIL \
                and time.time() - self._ram_warned > 600:
            self._ram_warned = time.time()
            log.warning("RAM crítica en vivo: %.1f GB libres", ram)
            self.chayo.say(self.chayo.line(
                "aviso_ram", "Morris, la compu se está quedando sin memoria. Cierra lo que no uses."))
