"""Spoken scene orders, handled locally (like clips): instant and always executed.

Through Gemini they were unreliable on the first live stream: "Ándale" without calling the
tool, or no answer at all when Google was slow. Gemini keeps the tools for odd phrasings.
Whisper variants seen live: "desplay", "pantalla de juego", "full face", "solo pantalla".
"""
import re

# An order needs a verb ("Chayo, el Play de hoy…" must not switch scenes)
VERB = re.compile(r"\b(pon|ponte|ponme|ponle|cambia|c[aá]mbia|cambiar|cambiate|p[aá]sa|p[aá]sate|"
                  r"v[aá]monos|vamos a|regresa|regr[eé]same|regresar|regrese|vete|manda|m[eé]te|"
                  r"switch|ir a)\w*", re.I)
SCENES = [  # first match wins: the most specific phrases first
    ("OnlyScreen", re.compile(r"solo (la )?pantalla|s[oó]lo pantalla|only ?screen|sin c[aá]mara|"
                              r"nada m[aá]s (el )?juego|pantalla sola", re.I)),
    ("Play", re.compile(r"\bplay\b|\bplei\b|\bpley\b|d[ei]s ?play|pantalla de(l)? juego|gameplay|"
                        r"escena de(l)? juego|\bjuego\b", re.I)),
    ("FullFace", re.compile(r"full ?face|ful ?f[ae]is|full ?f[ae]is|c[aá]mara completa|"
                            r"primer plano|la c[aá]mara\b", re.I)),
    ("Talking", re.compile(r"talking|tolkin|pl[aá]tica|con (el )?chat", re.I)),
    ("Starting", re.compile(r"starting|iniciando|pantalla de inicio", re.I)),
    ("Ended", re.compile(r"\bended\b|fin del stream|pantalla final|escena (de )?fin", re.I)),
]
PAUSE = re.compile(r"^\W*(?:\w+\W+){0,2}?(v[aá]monos a |vamos a |pon |ponte en |manda a )?(la )?pausa\W*$"
                   r"|\b(v[aá]monos|vamos|pon|ponte|manda\w*) (a |en )?(la )?pausa\b", re.I)
BACK = re.compile(r"\bregresamos\b|\bya regres[eé]\b|quita (la )?pausa|sal(imos|te)? de (la )?pausa|"
                  r"\bvolvimos\b|\bya estoy de vuelta\b", re.I)


def parse(text: str) -> tuple[str, str] | None:
    """('scene', key) | ('macro', 'pausa'|'regresar') | None. `text` is already addressed."""
    if "escaleta" in text.lower():  # "pausa en la escaleta" is not an OBS order
        return None
    has_verb = bool(VERB.search(text))
    if has_verb:
        for key, rx in SCENES:
            if rx.search(text):
                return "scene", key
    if BACK.search(text):  # before PAUSE: "quita la pausa"
        return "macro", "regresar"
    if PAUSE.search(text):
        return "macro", "pausa"
    return None
