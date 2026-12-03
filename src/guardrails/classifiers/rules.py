"""Clasificador por expresiones regulares: puntaje 1.0 si algún patrón coincide, 0.0 si no.

Los patrones vienen del YAML (no están en el código): así el paquete no sabe nada de
Nubbix ni de <ticket>. Cada regla puede, además, REEMPLAZAR lo que encontró (frases de
control → "[control-bloqueado]", ver docs/seguridad.md §2).

Las comparaciones se hacen sobre una copia sin tildes y en minúsculas (normalize.fold):
un patrón "ignora" encuentra "Ignorá" e "IGNORA".
"""

import re

from src.guardrails.classifiers.base import Classifier, Finding
from src.guardrails.normalize import fold


class Rule:
    def __init__(self, code: str, patterns: list[str], replace: str | None = None) -> None:
        self.code = code
        self.replace = replace
        # Los patrones del YAML se escriben sin tildes y en minúsculas (se comparan contra fold).
        self.regex = re.compile("|".join(f"(?:{pattern})" for pattern in patterns))


class RegexClassifier(Classifier):
    name = "regex"
    source = "rule"

    def __init__(self, rules: list[Rule]) -> None:
        super().__init__()
        self.rules = rules

    def classify(self, text: str) -> list[Finding]:
        folded = fold(text)
        findings = []
        for rule in self.rules:
            match = rule.regex.search(folded)
            if match:
                # El detalle es el fragmento ORIGINAL (mismas posiciones que en la copia).
                findings.append(Finding(rule.code, 1.0, text[match.start():match.end()]))
        return findings

    def apply_replacements(self, text: str) -> str:
        """Reemplaza en el texto original lo que encontraron las reglas con `replace`."""
        for rule in self.rules:
            if rule.replace is None:
                continue
            folded = fold(text)
            # De atrás hacia adelante: cada reemplazo cambia el largo y correría las posiciones.
            for match in reversed(list(rule.regex.finditer(folded))):
                text = text[:match.start()] + rule.replace + text[match.end():]
        return text
