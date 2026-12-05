"""What Chayo knows about Morris, learned from what he says on stream (no questionnaire).

Every few minutes while live, the new transcript (plus the personal questions Chayo asked) goes
to Gemini, which extracts only personal facts said by Morris himself: anecdotes, tastes,
opinions, firsts, rules, goals. Never where he lives or anything sensitive. Stored in
data/memoria/morris.jsonl; Morris can review and delete items on the escaleta page.

Used by: Chayo's interview questions (don't re-ask, sometimes follow up), her direct answers,
and the escaleta's personal dynamics ("La vez que…", "Retomando la otra vez").
"""
import json
import logging
import random
import re
import threading
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("memoria")

MAX_ITEMS, KEEP_ITEMS = 300, 180  # the file never grows without bound
# Hard filter on top of the prompt (the first backfill still kept "tiene una hija", names, region)
SENSITIVE = re.compile(
    r"\bhij[oa]s?\b|espos[oa]|novi[oa]|pareja|mam[aá]\b|madre|pap[aá]\b|padre\b|herman[oa]|prim[oa]s?\b"
    r"|t[ií][oa]s?\b|abuel|sobrin|suegr|familia|cuñad|ni[eé]t[oa]|\bnorte\b|norteñ|regio|m[eé]xico"
    r"|mexican|ciudad|estado de|colonia|vive en|es de \w|direcci|domicilio|empresa|salario|sueldo"
    r"|dinero|deuda|salud|enfermedad|m[eé]dic|hospital|religi|pol[ií]tic|apoda|llamad[oa] \w"
    r"|\bchayo\b|asistente|inteligencia artificial", re.I)
# Minor mechanics of the game being played are not talk material ("carga munición suelta")
TRIVIA = re.compile(r"munici[oó]n|cargador|vendas?\b|inventario|tecla|controles|nivel general|mira t[eé]rmica", re.I)
TIPOS = ("anecdota", "gusto", "odio", "opinion", "primera_vez", "regla", "meta", "dato")


class Memoria:
    def __init__(self, data_dir: Path, gemini_url: str, heard, listening_fn, every_s: float = 600):
        self.dir = data_dir / "memoria"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.file = self.dir / "morris.jsonl"
        self.gemini_url, self.heard, self.listening_fn = gemini_url, heard, listening_fn
        self.every_s = every_s
        self.questions: list[tuple[float, str]] = []  # (time, question Chayo asked)
        self._done_until = time.time()  # transcript already processed (start fresh each boot)
        self._lock = threading.Lock()
        threading.Thread(target=self._loop, daemon=True).start()

    # --- storage ---
    def items(self) -> list[dict]:
        if not self.file.exists():
            return []
        return [json.loads(l) for l in self.file.read_text(encoding="utf-8").splitlines() if l.strip()]

    def _save(self, items: list[dict]):
        self.file.write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items),
                             encoding="utf-8")

    def delete(self, item_id: str) -> bool:
        with self._lock:
            items = self.items()
            keep = [i for i in items if i["id"] != item_id]
            self._save(keep)
        return len(keep) < len(items)

    def context(self, limit: int = 14) -> str:
        """Short list for prompts: the newest half plus a random half (old stories come back)."""
        items = self.items()
        if not items:
            return ""
        half = limit // 2
        recent, rest = items[-half:], items[:-half]
        picked = recent + random.sample(rest, min(len(rest), limit - len(recent)))
        return "\n".join(f"- ({i['tipo']}, {i['fecha']}) {i['texto']}" for i in picked)

    def asked(self, question: str):
        self.questions.append((time.time(), question))
        self.questions = self.questions[-30:]

    # --- learning ---
    def _loop(self):
        last, was_live = time.time(), False
        while True:
            time.sleep(60)
            try:
                live = self.listening_fn()
                # every few minutes while live, and once more when the stream ends (the tail)
                if (live and time.time() - last >= self.every_s) or (was_live and not live):
                    last = time.time()
                    self.process()
                was_live = live
            except Exception as e:
                log.warning("Memoria: no se pudo procesar (%s)", e)

    def process(self, lines: list[dict] | None = None) -> int:
        """Extract personal facts from new transcript lines; returns how many were added."""
        if lines is None:
            lines = [h for h in self.heard if h["end"] > self._done_until]
            if lines:
                self._done_until = lines[-1]["end"]
        if len(lines) < 5:
            return 0
        start = lines[0]["start"]
        events = [(h["start"], f"Morris: {h['text']}") for h in lines]
        events += [(t, f"(Chayo le preguntó al oído: {q})") for t, q in self.questions if t >= start - 120]
        convo = "\n".join(text for _, text in sorted(events))[:12000]
        known = "\n".join(f"- {i['texto']}" for i in self.items()[-80:])
        prompt = f"""Transcripción de un stream en vivo de Morris (streamer mexicano). Lo que dice
viene de reconocimiento de voz (puede tener errores). Extrae SOLO datos PERSONALES que Morris
dice de SÍ MISMO y que sirvan para platicar en futuros streams:
anecdota (algo que le pasó), gusto, odio, opinion, primera_vez, regla (personal), meta, dato
(de su vida: hobbies, mascotas, comida favorita, trabajo en general, etc.).

NO extraigas: narración del juego en curso ("voy por la izquierda"), detalles mecánicos del
juego (armas, munición, objetos, controles, niveles) salvo una opinión fuerte o una anécdota
que se pueda contar; lo que dice el chat; saludos; cosas sobre Chayo o la IA; ni datos
SENSIBLES: dónde vive o de dónde es (ni región ni acento), dirección, ciudad, trabajo o empresa,
salud, dinero, familia (hijos, pareja, padres, hermanos), nombres o apodos de otras personas,
política o religión.
Si algo es dudoso por la transcripción, no lo pongas. Mejor pocos y seguros.
Escribe cada uno en tercera persona, corto y concreto (máx. 25 palabras), con el detalle
que lo hace contable ("De niño rompió un control del Nintendo 64 de su primo jugando Mario Kart").
No repitas lo que ya sabemos:
{known or "(nada todavía)"}

TRANSCRIPCIÓN:
{convo}

Responde SOLO JSON: {{"nuevos": [{{"tipo": "{'|'.join(TIPOS)}", "texto": "..."}}]}} (lista vacía si no hay nada)."""
        req = urllib.request.Request(f"{self.gemini_url}/generate",
                                     data=json.dumps({"prompt": prompt, "json_output": True}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=180) as r:
            text = json.load(r)["text"]
        found, _ = json.JSONDecoder().raw_decode(text[text.find("{"):])
        today = time.strftime("%Y-%m-%d")
        new = [{"id": f"{int(time.time() * 1000)}{k}", "tipo": n.get("tipo") if n.get("tipo") in TIPOS else "dato",
                "texto": str(n["texto"]).strip(), "fecha": today}
               for k, n in enumerate(found.get("nuevos") or [])
               if n.get("texto") and not SENSITIVE.search(n["texto"])
               and (n.get("tipo") == "anecdota" or not TRIVIA.search(n["texto"]))]  # stories stay
        if new:
            with self._lock:
                self._save(self.items() + new)
            log.info("Memoria: %d datos nuevos de Morris", len(new))
            if len(self.items()) > MAX_ITEMS:
                self.compact()
        return len(new)

    def compact(self):
        """Over MAX_ITEMS: merge duplicates/old trivia into KEEP_ITEMS so the file stays bounded."""
        items = self.items()
        listing = "\n".join(f"{i['id']} | {i['tipo']} | {i['texto']}" for i in items)
        prompt = (f"Lista de datos personales de un streamer (id | tipo | texto). Déjala en máximo "
                  f"{KEEP_ITEMS}: fusiona los repetidos o que dicen lo mismo (conserva el detalle más "
                  "concreto) y quita lo trivial. Prioriza anécdotas contables y opiniones fuertes.\n"
                  f"{listing}\n\nResponde SOLO JSON: {{\"conservar\": [{{\"id\": \"…\", \"texto\": \"…\"}}]}}")
        req = urllib.request.Request(f"{self.gemini_url}/generate",
                                     data=json.dumps({"prompt": prompt, "json_output": True}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=180) as r:
            text = json.load(r)["text"]
        keep, _ = json.JSONDecoder().raw_decode(text[text.find("{"):])
        by_id = {i["id"]: i for i in items}
        kept = [{**by_id[k["id"]], "texto": k.get("texto") or by_id[k["id"]]["texto"]}
                for k in keep.get("conservar", []) if k.get("id") in by_id][:KEEP_ITEMS]
        if len(kept) >= KEEP_ITEMS // 2:  # a broken answer never wipes the memory
            with self._lock:
                (self.dir / f"morris_{time.strftime('%Y%m%d_%H%M')}.bak.jsonl").write_text(
                    self.file.read_text(encoding="utf-8"), encoding="utf-8")
                self._save(kept)
            log.info("Memoria compactada: %d -> %d", len(items), len(kept))

    def backfill(self, transcript: Path, chunk: int = 120) -> int:
        """Learn from past streams' transcript.jsonl (done once by hand from the page/API)."""
        lines = [json.loads(l) for l in transcript.read_text(encoding="utf-8").splitlines() if l.strip()]
        added = 0
        for i in range(0, len(lines), chunk):
            try:
                added += self.process(lines[i:i + chunk])
            except Exception as e:
                log.warning("Memoria: bloque %d falló (%s)", i // chunk, e)
        return added
