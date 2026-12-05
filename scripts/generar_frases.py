"""Generate config/frases.yaml: 100+ lines per Chayo interaction, via the gemini service.

Run on the host with the gemini container up:
    .venv\\Scripts\\python.exe scripts\\generar_frases.py            (all categories)
    .venv\\Scripts\\python.exe scripts\\generar_frases.py agua chat  (only these)
Every line is checked against Chayo's rules (length, placeholders, banned words, repeated
openings, "compadre" quota) and duplicates are dropped; categories below MIN are retried.
"""
import json
import re
import sys
import unicodedata
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "config" / "frases.yaml"
GEN_URL = "http://127.0.0.1:8768/generate"
MIN, ASK = 100, 140

# key: (what it is, placeholders, max words)
CATS = {
    "agua": ("Le recuerda a Morris tomar agua durante el stream.", [], 14),
    "estirarse": ("Le recuerda estirarse, enderezar la espalda o moverse tantito.", [], 14),
    "animo": ("Lo felicita o anima porque algo le salió bien.", [], 14),
    "chat": ("Le avisa que el chat le está escribiendo y debe hacerle caso.", [], 14),
    "muerto": ("Lo levanta cuando acaba de morir o perder en el juego, sin burlarse de más.", [], 14),
    "pausa": ("Se despide un momento porque Morris se va a pausa.", [], 14),
    "regreso": ("Le da la bienvenida al volver de la pausa; ya está en vivo otra vez.", [], 14),
    "inicio": ("Arranca el stream: ya está en vivo, que salude y arranque con energía.", [], 14),
    "cierre": ("Final del stream: que se despida bien y agradezca.", [], 14),
    "clip_marcado": ("Confirma que ya marcó un clip (momento para editar después).", [], 8),
    "clip_arranco": ("Confirma que empezó a grabar el tramo de un clip (falta que diga cuándo termina).", [], 8),
    "clip_cerrado": ("Confirma que cerró un clip y dice cuántos segundos duró.", ["{seg}"], 10),
    "clip_duracion": ("Confirma que marcó un clip de los últimos segundos indicados.", ["{seg}"], 10),
    "escena_lista": ("Confirma que ya cambió a la escena pedida (el nombre de la escena va tal cual).", ["{escena}"], 8),
    "pausa_lista": ("Confirma que ya puso la pantalla de pausa y silenció el micrófono.", [], 8),
    "regreso_listo": ("Confirma que ya quitó la pausa y regresaron al aire.", [], 8),
    "sin_pausa": ("Le aclara que no estaba en pausa (pidió regresar sin estar en pausa).", [], 10),
    "ya_en_pausa": ("Le aclara que ya está en pausa (pidió pausa estando en pausa).", [], 10),
    "escena_error": ("No pudo cambiar la escena; que use el botón del Stream Deck.", [], 12),
    "escaleta_ocupada": ("Ya está armando una escaleta; que espere tantito.", [], 12),
    "escaleta_armando_juego": ("Va a investigar el juego indicado y armar la escaleta; tarda como un minuto.", ["{juego}"], 14),
    "escaleta_armando_podcast": ("Va a investigar los temas del podcast que le pidió y armar la escaleta; tarda como un "
                                 "minuto. No digas cuántos temas ni cuáles.", [], 14),
    "escaleta_lista": ("Avisa que ya quedó lista la escaleta y dice su título.", ["{titulo}"], 14),
    "escaleta_error": ("No pudo armar la escaleta; que la haga en la página.", [], 12),
    "aviso_al_aire": ("Al salir en vivo, le avisa que el chequeo encontró algo mal y que revise el chequeo de la "
                      "escaleta. NO digas qué falla (eso se agrega después), nada de 'audio', 'imagen', 'red'.", [], 14),
    "aviso_disco": ("Le avisa que al disco le quedan pocos minutos de grabación (los minutos van en el número).", ["{min}"], 14),
    "aviso_ram": ("Le avisa que la computadora se está quedando sin memoria y que cierre programas que no use.", [], 14),
    # Seeds for Gemini-composed pushes (an idea to adapt, not read literally)
    "ideas_silencio": ("Idea CONCRETA para que Morris hable YA cuando lleva rato callado en vivo; "
                       "sirve para cualquier juego o plática (anécdota, pregunta al chat, narrar, opinar, "
                       "contar un dato, describir lo que ve). Cada idea diferente.", [], 18),
    "ideas_energia": ("Idea CONCRETA para subirle la energía cuando anda apagado: un reto, una "
                      "exageración divertida, un juego con el chat, una apuesta, una voz, un conteo. "
                      "Sin regaños. Cada idea diferente.", [], 18),
    "ideas_cambio": ("Idea CONCRETA de cambio de dinámica cuando lleva mucho en lo mismo: reto, "
                     "votación del chat, cambiar estrategia, top 3, ranking, pregunta polémica ligera, "
                     "mini concurso. Cada idea diferente.", [], 18),
    # Seeds for Chayo the interviewer (silences): personal, easy to answer with a story or opinion
    "preguntas_personales": ("Pregunta PERSONAL corta para que Morris platique de él mientras juega en "
                             "vivo: infancia y primeros juegos, recuerdos, manías, gustos y odios, "
                             "opiniones impopulares, confesiones gamer, hipotéticas divertidas, "
                             "aprendizajes, rutinas, 'la vez que…'. Fácil de contestar con una historia "
                             "u opinión. NADA íntimo ni sensible: ni dónde vive o de dónde es, ni dinero, "
                             "pareja, salud, familia, política o religión. Todas distintas.", [], 18),
    # How to phrase a free answer (rotated so the answers don't all sound the same)
    "estilos": ("Instrucción breve de ESTILO para que Chayo varíe la FORMA de contestar (no es una frase "
                "para decir). Solo forma: largo, estructura, tono, ritmo, cómo arrancar o rematar. NUNCA "
                "contenido ni situaciones concretas (nada de suscriptores, lentes, video, chat, juego). "
                "Ejemplos: 'Arranca directo con el dato, sin saludo', 'Usa una comparación chistosa', "
                "'Contesta en una sola frase seca', 'Remata con una exageración', 'Empieza con una "
                "pregunta corta'. En imperativo, cada una distinta.", [], 12),
}

RULES = """Chayo es la productora del stream de Morris (streamer mexicano de videojuegos y
podcast, audiencia de 20 a 36 años). Le habla SOLO a él, al audífono; el público no la oye.
Su forma de hablar: español mexicano norteño 'golpeado', natural: directa, seca, segura,
frases cortas, con chispa. Nada fresa ('o sea', 'tipo', vocales alargadas), sin anglicismos.
PROHIBIDO: 'mijo'; decirle 'raza' a Morris ('la raza' = el público/chat, solo así se usa);
mencionar de dónde es Morris o ella, o lugares; estereotipos (carne asada, asador, carbón,
hielera, sombrero, rancho, suegra, troca); bromas de muerte real, suicidio o hacerse daño;
groserías fuertes; emojis.
VARIEDAD (lo más importante): cada frase con estructura y palabra inicial distintas; mezcla
afirmaciones, preguntas, órdenes suaves, bromas ligeras. 'compadre' en máximo 1 de cada 10
frases; no abuses de 'nombre', 'ya estuvo', 'ándale', 'eso mero', 'pélalos'. Puedes usar o no
el nombre 'Morris' (en menos de la mitad)."""

BANNED = re.compile(
    r"\bmijo\b|o sea|\btipo\b|carne asada|asador|carb[oó]n|hielera|sombrero|rancho|suegra|troca"
    r"|suicid|m[aá]tate|aviéntate|\bputo|\bpendej|\bverga|chinga|\bculero|monterrey|nuevo le[oó]n"
    r"|sonora|chihuahua|sinaloa|tamaulipas|coahuila|m[eé]xico|regio", re.I)
RAZA_TO_MORRIS = re.compile(r"^\W*raza\b|,\s*raza\W*$", re.I)


def norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s.lower())
    return re.sub(r"[^a-z0-9 ]", "", "".join(c for c in s if unicodedata.category(c) != "Mn")).strip()


def valid(line: str, holders: list[str], max_words: int) -> bool:
    if not line or len(line.split()) > max_words or BANNED.search(line):
        return False
    if any(h not in line for h in holders) or set(re.findall(r"\{\w+\}", line)) - set(holders):
        return False
    return not RAZA_TO_MORRIS.search(line)


def ask(key: str, have: list[str], n: int) -> list[str]:
    desc, holders, max_words = CATS[key]
    ph = (f"Cada frase DEBE incluir exactamente {', '.join(holders)} (se reemplaza después; "
          "escríbelo con llaves tal cual).\n" if holders else "Sin llaves ni marcadores.\n")
    avoid = ("Ya tengo estas, NO las repitas ni las parafrasees:\n- " + "\n- ".join(have[-120:]) + "\n"
             if have else "")
    prompt = (f"{RULES}\n\nTAREA: escribe {n} frases distintas para esta situación:\n{desc}\n{ph}"
              f"Máximo {max_words} palabras cada una.\n{avoid}"
              'Devuelve SOLO JSON: {"frases": ["...", "..."]}')
    req = urllib.request.Request(GEN_URL, data=json.dumps({"prompt": prompt, "json_output": True}).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=240) as r:
        text = json.load(r)["text"]
    text = re.sub(r"^```(?:json)?|```$", "", text.strip()).strip()
    obj, _ = json.JSONDecoder().raw_decode(text[text.find("{"):])  # ignores trailing junk
    return [str(x).strip().strip('"') for x in obj.get("frases", [])]


def build(key: str, current: list[str]) -> list[str]:
    _, holders, max_words = CATS[key]
    lines, seen, openers = [], set(), {}
    compadre_cap = None

    def add(cands):
        nonlocal compadre_cap
        for c in cands:
            c = re.sub(r"\s+", " ", c)
            k = norm(c)
            if k in seen or not valid(c, holders, max_words):
                continue
            op = " ".join(k.split()[:2])
            if openers.get(op, 0) >= 3:  # no more than 3 lines starting the same way
                continue
            if "compadre" in k and sum("compadre" in norm(x) for x in lines) >= max(3, len(lines) // 10):
                continue
            seen.add(k)
            openers[op] = openers.get(op, 0) + 1
            lines.append(c)

    add(current)
    for attempt in range(4):
        if len(lines) >= MIN:
            break
        try:
            add(ask(key, lines, ASK - len(lines) if lines else ASK))
        except Exception as e:
            print(f"  {key}: intento {attempt + 1} falló: {e}")
        print(f"  {key}: {len(lines)} frases")
    return lines


def main():
    data = yaml.safe_load(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    data = data or {}
    keys = sys.argv[1:] or list(CATS)
    old = yaml.safe_load((ROOT / "config" / "chayo.yaml").read_text(encoding="utf-8"))["events"]
    for key in keys:
        print(f"{key}…")
        data[key] = build(key, data.get(key) or old.get(key, []))
        # Save after every category so a failure doesn't lose the rest
        header = ("# Frases de Chayo: 100+ por interacción. Generadas con scripts/generar_frases.py\n"
                  "# y filtradas con sus reglas. Se pueden editar a mano (una por línea).\n"
                  "# Selección tipo baraja: no se repite ninguna hasta usar todas.\n"
                  "# ideas_* son semillas para los empujones (Gemini las adapta), estilos = cómo contestar.\n")
        OUT.write_text(header + yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=200),
                       encoding="utf-8")
    short = {k: len(v) for k, v in data.items() if len(v) < MIN}
    print("Listo." if not short else f"Faltan frases en: {short}")


if __name__ == "__main__":
    main()
