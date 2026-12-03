"""Filtración del prompt: ¿el texto contiene alguno de los textos protegidos?

El pipeline pasa el canary de la consulta y, si quiere, fragmentos distintivos de su
system (por ejemplo, los títulos de sus secciones). Este paquete no sabe qué son: solo
busca coincidencias exactas. Ver docs/seguridad.md, "Canary".
"""

from src.guardrails.classifiers.base import Finding

CODE = "canary_leak"


def find_leaks(text: str, protected: list[str]) -> list[Finding]:
    """Un hallazgo (puntaje 1.0) si aparece al menos un texto protegido."""
    hits = [fragment for fragment in protected if fragment and fragment in text]
    if not hits:
        return []
    return [Finding(CODE, 1.0, f"{len(hits)} fragmento(s) protegido(s)")]
