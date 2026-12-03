"""Normalización del texto antes de clasificarlo.

Sin esto, la regex no vería un "ignorá" escrito con un carácter invisible en el medio
("ign​orá") ni con letras de ancho completo. Es la misma función que
prompts.sanitize_ticket() usa en sus pasos 1 y 2: está repetida a propósito, porque este
paquete no puede depender del proyecto (docs/seguridad.md, "Duplicación aceptada").
"""

import unicodedata

_KEEP_CONTROL = {"\n", "\t"}


def normalize(text: str) -> str:
    """NFKC y sin caracteres invisibles ni de control (salvo salto de línea y tabulación)."""
    text = unicodedata.normalize("NFKC", text)
    return "".join(
        char for char in text
        if char in _KEEP_CONTROL or unicodedata.category(char) not in ("Cc", "Cf")
    )


def fold(text: str) -> str:
    """Copia para COMPARAR: minúsculas y sin tildes ("Ignorá" → "ignora").

    Tiene exactamente el mismo largo que el texto: cada carácter se reemplaza por uno solo.
    Así, una coincidencia encontrada en la copia marca las mismas posiciones en el original,
    y el reemplazo se puede hacer sobre el texto original.
    """
    return "".join(unicodedata.normalize("NFD", char)[0].lower()[:1] or char for char in text)
