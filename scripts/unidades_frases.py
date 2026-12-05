"""Placeholders carry their unit ("34 segundos", "12 minutos", "3 temas"): drop the unit that
some generated lines repeat after the placeholder, so nothing says "34 segundos segundos"."""
import re
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "config" / "frases.yaml"
UNITS = {"seg": r"seg(?:undos?|s)?\.?", "min": r"min(?:utos?|s)?\.?", "n": r"temas?"}

text = PATH.read_text(encoding="utf-8")
for key, unit in UNITS.items():
    text = re.sub(r"\{" + key + r"\}\s+(?:de\s+)?" + unit, "{" + key + "}", text, flags=re.I)
PATH.write_text(text, encoding="utf-8")
print("ok")
