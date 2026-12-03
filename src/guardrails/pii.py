"""Datos personales (PII): detectar y enmascarar mails, teléfonos y tarjetas.

Minimización (clase L4, privacidad): el modelo recibe lo mínimo necesario. Un mail o un
número de tarjeta no ayudan a CLASIFICAR un ticket, y si llegan al modelo pueden terminar
repetidos en el answer.

- Tarjeta: 13 a 19 dígitos (con espacios o guiones) que además pasan el algoritmo de Luhn.
  Sin Luhn, cualquier número largo (un CUIT, un número de factura) parecería una tarjeta.
  Se enmascara conservando los últimos 4 dígitos, que sirven para identificarla.
- Teléfono: 8 a 15 dígitos, con + opcional. Limitación aceptada: un número de comprobante
  largo también se enmascara.
"""

import re

EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
CARD = re.compile(r"\b\d(?:[ -]?\d){12,18}\b")
PHONE = re.compile(r"(?<![\w])\+?\d(?:[ -]?\d){7,14}\b")


def luhn_ok(number: str) -> bool:
    """Algoritmo de Luhn: el dígito verificador de las tarjetas."""
    digits = [int(char) for char in number if char.isdigit()]
    total = 0
    for position, digit in enumerate(reversed(digits)):
        if position % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return len(digits) >= 13 and total % 10 == 0


def mask_pii(text: str) -> tuple[str, list[str]]:
    """Devuelve (texto enmascarado, tipos encontrados), por ejemplo ["tarjeta", "email"].

    Orden: tarjetas primero (una tarjeta también parecería un teléfono), después mails y
    teléfonos.
    """
    found = []

    def mask_card(match: re.Match) -> str:
        if not luhn_ok(match.group(0)):
            return match.group(0)  # número largo que no es tarjeta: lo evalúa PHONE después
        found.append("tarjeta")
        last4 = "".join(char for char in match.group(0) if char.isdigit())[-4:]
        return f"[tarjeta ****{last4}]"

    def mask(kind: str, label: str):
        def replace(match: re.Match) -> str:
            found.append(kind)
            return label
        return replace

    text = CARD.sub(mask_card, text)
    text = EMAIL.sub(mask("email", "[email]"), text)
    text = PHONE.sub(mask("telefono", "[teléfono]"), text)
    return text, sorted(set(found))
