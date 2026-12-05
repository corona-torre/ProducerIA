"""Objective post-stream report: how Morris came across (not how he feels inside).

  .venv\\Scripts\\python.exe scripts\\reporte_stream.py [stem]     (default: newest transcript)
Input: data/transcripciones/<stem>.jsonl (mic only; "db" per line when available).
Output: data/reportes/<stem>.md / .json. Every number is computed here; Gemini only reads the
numbers + excerpts, and every quote it uses is checked against the transcript (bad ones dropped).
No diagnoses, no guesses about his inner state, no health, family or private topics.
"""
import json
import re
import statistics
import sys
import unicodedata
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SRC, OUT = DATA / "transcripciones", DATA / "reportes"
GEN_URL = "http://127.0.0.1:8768/generate"
BLOCK_MIN = 15
NUM = re.compile(r"\d+(?:\.\d+)?")

MARKERS = {
    "frustracion": r"qu[eé] chafa|no mames|me lleva|maldit|qu[eé] coraje|no puede ser|ay no|"
                   r"otra vez no|ya me mataron|me mataron|qu[eé] onda con|est[aá] rot[oa]|tramp",
    "disfrute": r"jaj|jej|qu[eé] (?:bonito|chido|padre|rico|bueno)|me encanta|me gusta|eso es|"
                r"le sabe|qu[eé] buena|est[aá] (?:bueno|chido|padre)|ya qued[oó]|lo logr",
    "chat": r"\braza\b|\bchat\b|gracias por|bienvenid|ustedes|qu[eé] opinan|d[ií]ganme|"
            r"s[ií]ganme|s[ií]gueme|follow|comenten|\bbrudders?\b",
}


def words(t: str) -> list[str]:
    t = unicodedata.normalize("NFKD", t.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.findall(r"[a-z0-9ñ]+", t)


def load(stem: str) -> list[dict]:
    f = SRC / f"{stem}.jsonl"
    return [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]


def metrics(lines: list[dict]) -> dict:
    t0 = lines[0]["start"]
    dur = (lines[-1]["end"] - t0) / 60
    gaps = [(b["start"] - a["end"], (a["end"] - t0) / 60) for a, b in zip(lines, lines[1:])]
    text = " ".join(l["text"] for l in lines)
    count = {k: len(re.findall(v, text, re.I)) for k, v in MARKERS.items()}
    dbs = [l["db"] for l in lines if l.get("db") is not None and l["db"] > -60]
    blocks = []
    for i in range(0, int(dur) + 1, BLOCK_MIN):
        bl = [l for l in lines if i <= (l["start"] - t0) / 60 < i + BLOCK_MIN]
        bt = " ".join(l["text"] for l in bl)
        bdb = [l["db"] for l in bl if l.get("db") is not None and l["db"] > -60]
        blocks.append({"min": i, "habla_pct": round(100 * sum(l["end"] - l["start"] for l in bl) / (BLOCK_MIN * 60)),
                       "palabras": len(bt.split()),
                       "voz_db": round(statistics.mean(bdb), 1) if bdb else None,
                       **{k: len(re.findall(v, bt, re.I)) for k, v in MARKERS.items()}})
    blocks = [b for b in blocks if b["min"] + 5 <= dur]  # a last block of 1-4 min would look like a "drop"
    longest = sorted(gaps, reverse=True)[:5]
    full = [b for b in blocks if b["min"] + BLOCK_MIN <= dur] or blocks  # ignore the cut last block
    conteos = {  # precomputed so the writer never has to count (it miscounted once)
        "tramos_total": len(full),
        **{f"tramos_sin_{k}": sum(b[k] == 0 for b in full) for k in MARKERS},
        "tramo_que_mas_hablaste_min": max(full, key=lambda b: b["habla_pct"])["min"],
        "tramo_que_menos_hablaste_min": min(full, key=lambda b: b["habla_pct"])["min"],
    }
    return {
        "conteos": conteos,
        "duracion_min": round(dur), "habla_pct": round(100 * sum(l["end"] - l["start"] for l in lines) / 60 / max(dur, 1)),
        "palabras_min": round(len(text.split()) / max(dur, 1)),
        "silencios_30s": sum(g >= 30 for g, _ in gaps), "silencios_2min": sum(g >= 120 for g, _ in gaps),
        "silencios_mas_largos": [{"min": round(m), "duracion_min": round(g / 60, 1)} for g, m in longest if g >= 60],
        "voz_db_media": round(statistics.mean(dbs), 1) if dbs else None,
        "marcadores": count, "por_bloque": blocks,
    }


def previous(stem: str, n: int = 5) -> list[dict]:
    out = []
    for f in sorted(OUT.glob("*.json")):
        if f.stem < stem:
            try:
                out.append({"stream": f.stem, **json.loads(f.read_text(encoding="utf-8"))["metricas_resumen"]})
            except Exception:
                pass
    return out[-n:]


def excerpts(lines: list[dict], m: dict) -> str:
    """Excerpts around the moments the numbers point at (best/worst blocks + start/end)."""
    t0 = lines[0]["start"]
    picks = {0, m["por_bloque"][-1]["min"]}
    by = m["por_bloque"]
    for key in ("habla_pct", "disfrute", "frustracion", "chat"):
        picks.add(max(by, key=lambda b: b[key])["min"])
    picks.add(min(by, key=lambda b: b["habla_pct"])["min"])
    out = []
    for p in sorted(picks):
        bl = [l for l in lines if p <= (l["start"] - t0) / 60 < p + BLOCK_MIN][:30]
        out.append(f"[min {p}-{p + BLOCK_MIN}] " + " / ".join(l["text"] for l in bl))
    return "\n".join(out)[:9000]


def quote_ok(quote: str, lines: list[dict], minute: int | None) -> bool:
    """A quote counts only if its words appear in order in the transcript near that minute."""
    q = words(quote)
    if len(q) < 2:
        return False
    t0 = lines[0]["start"]
    pool = [l for l in lines if minute is None or abs((l["start"] - t0) / 60 - minute) <= 20]
    hay = " ".join(" ".join(words(l["text"])) for l in pool)
    return " ".join(q) in hay


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    stems = sorted(f.stem for f in SRC.glob("*.jsonl") if f.stat().st_size > 0)
    stem = sys.argv[1] if len(sys.argv) > 1 else (stems[-1] if stems else None)
    if not stem:
        print("No hay transcripciones."); return
    lines = load(stem)
    if len(lines) < 20:
        print(f"{stem}: muy poco audio para un reporte."); return
    m = metrics(lines)
    prev = previous(stem)
    prompt = f"""Eres coach de comunicación para streamers. Analiza CÓMO SE MOSTRÓ Morris en su
último stream (MrMorrisGamer, streamer mexicano), solo con los números y extractos que te doy.

PROHIBIDO: diagnósticos, psicología, suposiciones sobre lo que siente por dentro, salud,
familia, trabajo, dinero, lugar, nombres de personas cercanas. Describe conducta observable
("tu voz bajó", "hablaste menos", "dijiste X"), nunca estados internos ("estabas triste").
Toda conclusión necesita evidencia: un número de abajo o una cita LITERAL del extracto con su
minuto. Si no hay evidencia, no lo digas. Las citas se revisan contra la transcripción y las
que no existan se borran. NO cuentes, sumes ni calcules nada tú: usa los números tal cual
vienen (en "conteos" ya están contados los tramos); un hallazgo con una cifra que no esté
abajo se borra automáticamente.

NÚMEROS DE ESTE STREAM (voz_db: volumen de tu voz, más alto = más fuerte; marcadores =
veces que aparecieron expresiones de frustración, disfrute y de hablarle al chat):
{json.dumps(m, ensure_ascii=False)}

STREAMS ANTERIORES (para comparar):
{json.dumps(prev, ensure_ascii=False) if prev else "(es el primero con reporte)"}

EXTRACTOS (solo micrófono, voz a texto con posibles errores):
{excerpts(lines, m)}

Responde SOLO JSON:
{{"resumen": "2 frases, solo hechos medidos",
  "hallazgos": [{{"titulo": "corto", "detalle": "qué pasó, con el número", "minuto": 0,
                 "cita": "frase literal del extracto o vacío", "tipo": "bien|mejorar"}}],
  "comparacion": "contra los anteriores, solo con números (vacío si no hay anteriores)",
  "para_el_proximo": ["3 acciones concretas que salen de los hallazgos"]}}
4 a 7 hallazgos, mezcla de "bien" y "mejorar"."""
    req = urllib.request.Request(GEN_URL, data=json.dumps({"prompt": prompt, "json_output": True}).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        rep = json.loads(json.load(r)["text"])

    dropped, bad_num = [], []
    for h in rep.get("hallazgos", []):
        if h.get("cita") and not quote_ok(h["cita"], lines, h.get("minuto")):
            dropped.append(h["cita"])
            h["cita"] = ""
    # every number it writes must be one we measured (or a block minute); else the finding goes
    allowed = set(NUM.findall(json.dumps({"m": m, "p": prev}))) | {str(BLOCK_MIN)}
    allowed |= {str(int(float(x))) for x in list(allowed)}
    unsupported = lambda t: [n for n in NUM.findall(t or "") if n not in allowed]
    keep = []
    for h in rep.get("hallazgos", []):
        if unsupported(h.get("detalle", "")) or unsupported(h.get("titulo", "")):
            bad_num.append(f"{h.get('titulo')}: {h.get('detalle')}")
        else:
            keep.append(h)
    rep["hallazgos"] = keep
    for k in ("resumen", "comparacion"):
        sents = re.split(r"(?<=[.!?])\s+", rep.get(k) or "")
        rep[k] = " ".join(s for s in sents if not unsupported(s))
    rep["para_el_proximo"] = [a for a in rep.get("para_el_proximo", []) if not unsupported(a)]
    rep["citas_borradas"], rep["hallazgos_borrados"] = dropped, bad_num

    when = datetime.fromtimestamp(lines[0]["start"])
    res = {k: m[k] for k in ("duracion_min", "habla_pct", "palabras_min", "silencios_30s", "silencios_2min", "voz_db_media")}
    res.update(m["marcadores"])
    (OUT / f"{stem}.json").write_text(json.dumps({"metricas": m, "metricas_resumen": res, "reporte": rep},
                                                 ensure_ascii=False, indent=2), encoding="utf-8")
    hh = lambda mn: f"{mn // 60}:{mn % 60:02d}"
    md = [f"# Reporte del stream {when:%d/%m/%Y %H:%M}", "",
          f"_Cómo te mostraste (conducta medida), no cómo te sentías. Generado {datetime.now():%d/%m %H:%M}._", "",
          f"**{rep.get('resumen', '')}**", "", "## Números", "",
          "| Duración | Hablas | Palabras/min | Silencios ≥30 s | ≥2 min | Frustración | Disfrute | Al chat |",
          "|---|---|---|---|---|---|---|---|",
          f"| {m['duracion_min']} min | {m['habla_pct']} % | {m['palabras_min']} | {m['silencios_30s']} | "
          f"{m['silencios_2min']} | {m['marcadores']['frustracion']} | {m['marcadores']['disfrute']} | {m['marcadores']['chat']} |",
          "", "### Por tramos de 15 min", "", "| Tramo | Hablas | Volumen voz | Frustración | Disfrute | Al chat |", "|---|---|---|---|---|---|"]
    md += [f"| {hh(b['min'])} | {b['habla_pct']} % | {b['voz_db'] if b['voz_db'] is not None else '–'} dB | "
           f"{b['frustracion']} | {b['disfrute']} | {b['chat']} |" for b in m["por_bloque"]]
    if m["silencios_mas_largos"]:
        md += ["", "Silencios más largos: " + ", ".join(f"{s['duracion_min']} min en {hh(s['min'])}" for s in m["silencios_mas_largos"])]
    md += ["", "## Hallazgos", ""]
    for h in rep.get("hallazgos", []):
        mark = "✅" if h.get("tipo") == "bien" else "🔧"
        cita = f" — _“{h['cita']}”_" if h.get("cita") else ""
        md.append(f"- {mark} **{h.get('titulo', '')}** (min {h.get('minuto', '?')}): {h.get('detalle', '')}{cita}")
    if rep.get("comparacion"):
        md += ["", "## Contra tus streams anteriores", "", rep["comparacion"]]
    md += ["", "## Para el próximo", ""] + [f"{i}. {a}" for i, a in enumerate(rep.get("para_el_proximo", []), 1)]
    if dropped:
        md += ["", f"_Se borraron {len(dropped)} citas que no aparecían en tu transcripción._"]
    if bad_num:
        md += [f"_Se borraron {len(bad_num)} hallazgos con cifras que no salían de las mediciones._"]
    md += ["", "_El volumen y las palabras salen del reconocimiento de voz: el ruido del juego puede bajar las cifras._"]
    (OUT / f"{stem}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
