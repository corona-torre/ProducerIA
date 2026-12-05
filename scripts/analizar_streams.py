"""How Morris streams: measured numbers + a Gemini read of samples -> data/analisis/estilo_morris.md

  .venv\\Scripts\\python.exe scripts\\analizar_streams.py
Reads data/transcripciones/*.jsonl (past recordings) and data/transcript.jsonl (live, by day).
Numbers are computed here (talk %, silences, words/min, catchphrases); Gemini only reads
samples and the numbers, and must not invent anything beyond them.
"""
import json
import re
import statistics
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = DATA / "analisis"
GEN_URL = "http://127.0.0.1:8768/generate"
STOP = set("""de la que el en y a los se no un por con las lo para es una me ya le su al más pero
como si o mi este esta eso ahí aquí bueno pues entonces o sea nada qué que va vamos voy hay
está están es son fue era tiene tengo te nos les del lo la yo tú él ella ni muy bien así""".split())


def load_sessions() -> dict[str, list[dict]]:
    sessions = {}
    for f in sorted((DATA / "transcripciones").glob("*.jsonl")):
        lines = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
        if lines:
            sessions[f.stem] = lines
    # data/transcript.jsonl (live) is left out: it only has what Chayo heard while listening,
    # so its silences and talk % would be wrong.
    return sessions


def stats(lines: list[dict]) -> dict:
    dur = (lines[-1]["end"] - lines[0]["start"]) / 60
    talk = sum(l["end"] - l["start"] for l in lines) / 60
    gaps = [b["start"] - a["end"] for a, b in zip(lines, lines[1:])]
    words = sum(len(l["text"].split()) for l in lines)
    return {"inicio": datetime.fromtimestamp(lines[0]["start"]).strftime("%a %d/%m %H:%M"),
            "duracion_min": round(dur), "habla_pct": round(100 * talk / max(dur, 1)),
            "palabras_min": round(words / max(dur, 1)),
            "silencios_30s": sum(g >= 30 for g in gaps), "silencios_2min": sum(g >= 120 for g in gaps),
            "silencio_max_min": round(max(gaps, default=0) / 60, 1),
            "silencio_mediano_s": round(statistics.median(gaps), 1) if gaps else 0}


def catchphrases(all_lines: list[dict], n: int = 40) -> list[tuple[str, int]]:
    grams = Counter()
    for l in all_lines:
        w = re.findall(r"[a-záéíóúñü]+", l["text"].lower())
        for k in (2, 3):
            for i in range(len(w) - k + 1):
                g = w[i:i + k]
                if not all(x in STOP for x in g):
                    grams[" ".join(g)] += 1
    return grams.most_common(n)


def sample(lines: list[dict], parts: int = 6, per: int = 25) -> str:
    """Slices from beginning, middle and end so the read covers the whole stream."""
    step = max(len(lines) // parts, 1)
    out = []
    for i in range(0, len(lines), step):
        block = lines[i:i + per]
        if block:
            minute = int((block[0]["start"] - lines[0]["start"]) / 60)
            out.append(f"[min {minute}] " + " / ".join(l["text"] for l in block))
    return "\n".join(out)[:7000]


def main():
    sessions = load_sessions()
    if not sessions:
        print("No hay transcripciones."); return
    table = {k: stats(v) for k, v in sessions.items()}
    phrases = catchphrases([l for v in sessions.values() for l in v])
    numbers = "\n".join(f"- {k}: {json.dumps(s, ensure_ascii=False)}" for k, s in table.items())
    samples = "\n\n".join(f"### {k}\n{sample(v)}" for k, v in sessions.items())
    prompt = f"""Eres analista de contenido de streaming. Estas son transcripciones (solo el micrófono,
por reconocimiento de voz: puede tener errores) de los últimos streams de Morris (MrMorrisGamer),
streamer mexicano con audiencia muy pequeña que quiere crecer y sacar clips virales.

NÚMEROS MEDIDOS por stream (habla_pct = % del tiempo que habla; silencios_30s = pausas de 30 s o
más; palabras_min = ritmo):
{numbers}

FRASES QUE MÁS REPITE (n-gramas y veces):
{", ".join(f"{p} ({c})" for p, c in phrases)}

MUESTRAS (inicio, mitad y final de cada stream):
{samples}

Escribe en español, claro y directo (Morris NO es profesional de la conducción), en Markdown:
1. **Tu tipo de stream**: qué juegas, cómo arrancas, cómo cierras, cuánto platicas vs. juegas.
2. **Lo que ya haces bien** (con ejemplos reales de las muestras, citados).
3. **Dónde se cae** (silencios, narración plana, momentos sin gancho), apoyado en los números.
4. **Tu forma de hablar**: muletillas y frases tuyas (de la lista), tono. Separa las que le dan
   personalidad (conservar) de las que cansan (reducir).
5. **Momentos con potencial de clip** que ya pasaron (cita la frase y el stream).
6. **5 recomendaciones concretas** para los próximos streams (qué hacer, no teoría).
7. **Para Chayo**: 10 frases o expresiones REALES de Morris (de las muestras) que Chayo puede
   reconocer o retomar, y 5 temas personales que salieron y dan para platicar.
No inventes nada que no esté en los números o las muestras; si algo no se puede saber, dilo.
PRIVACIDAD (obligatorio): NO menciones familia (hijos, pareja, padres), nombres de personas
reales cercanas, ciudad/estado/región, trabajo, salud, dinero real, duelos ni muertes, política
ni religión, aunque aparezcan en las muestras. Los temas personales deben ser de gustos, juegos,
opiniones, hábitos de stream y anécdotas de juego.
Nota: palabras_min es aproximado (el reconocimiento de voz pierde palabras con ruido del juego);
no saques conclusiones fuertes de ese número."""
    req = urllib.request.Request(GEN_URL, data=json.dumps({"prompt": prompt}).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        text = json.load(r)["text"]
    OUT.mkdir(parents=True, exist_ok=True)
    head = "| Stream | Inicio | Duración | Hablas | Palabras/min | Silencios ≥30 s | ≥2 min | Silencio más largo |\n|---|---|---|---|---|---|---|---|\n"
    rows = "".join(f"| {k} | {s['inicio']} | {s['duracion_min']} min | {s['habla_pct']} % | {s['palabras_min']} | "
                   f"{s['silencios_30s']} | {s['silencios_2min']} | {s['silencio_max_min']} min |\n" for k, s in table.items())
    md = (f"# Cómo stream-ea Morris\n\n_Generado {datetime.now():%d/%m/%Y %H:%M} con {len(sessions)} streams._\n\n"
          f"## Números medidos\n\n{head}{rows}\n{text}\n")
    (OUT / "estilo_morris.md").write_text(md, encoding="utf-8")
    (OUT / "estilo_morris.json").write_text(json.dumps({"numeros": table, "frases": phrases}, ensure_ascii=False, indent=2),
                                            encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
