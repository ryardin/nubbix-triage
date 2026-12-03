"""Interfaz común de los clasificadores.

Cada clasificador recibe un texto y devuelve hallazgos: (código, puntaje 0..1, detalle).
No decide nada: eso lo hacen los umbrales (decision.py). Si no puede evaluar (timeout,
error de API, respuesta inválida), lanza ClassifierError y Guardrails falla cerrado (flag).
"""

from abc import ABC, abstractmethod


class ClassifierError(Exception):
    """El clasificador no pudo evaluar el texto."""


class Finding:
    """Un hallazgo: qué código, con qué puntaje. `detail` nunca va a las métricas."""

    def __init__(self, code: str, score: float, detail: str = "") -> None:
        self.code = code
        self.score = score
        self.detail = detail

    def __repr__(self) -> str:
        return f"Finding({self.code!r}, {self.score})"


class Classifier(ABC):
    name: str = "base"
    source: str = "model"   # "rule" para los deterministas (regex)

    def __init__(self) -> None:
        # Tokens que gastó la ÚLTIMA llamada real a un modelo (para sumar al costo).
        self.last_usage: list[dict] = []

    @abstractmethod
    def classify(self, text: str) -> list[Finding]:
        """Evalúa el texto. Lanza ClassifierError si no puede."""
