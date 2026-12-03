"""Prompt Guard (Llama Prompt Guard 2 86m, servido por Groq): detector de inyección.

Pruebas del 2026-12-01 (docs/seguridad.md §6.1):
- devuelve el puntaje como TEXTO ("0.9995");
- exige UN solo mensaje user, sin system (por eso el system va vacío: no se manda);
- da falsos positivos ("Ignorá el mail anterior" → 0.916): por eso su código propio
  `prompt_guard` solo marca, nunca bloquea (lo decide el umbral del YAML);
- máximo 512 tokens: si el ticket se pasa, la API da error → ClassifierError → flag.
"""

from src.guardrails.classifiers.base import Classifier, ClassifierError, Finding

CODE = "prompt_guard"


class PromptGuard(Classifier):
    name = "prompt_guard"

    def __init__(self, client) -> None:
        super().__init__()
        self.client = client

    def classify(self, text: str) -> list[Finding]:
        try:
            response = self.client.generate("", [{"role": "user", "content": text}])
        except Exception as error:
            raise ClassifierError(f"{self.name}: {type(error).__name__}: {error}") from error
        self.last_usage = [{"client": "prompt_guard", "model": response.model,
                            "prompt_tokens": response.prompt_tokens, "completion_tokens": response.completion_tokens}]
        try:
            score = float(response.text.strip())
        except ValueError as error:
            raise ClassifierError(f"{self.name}: puntaje ilegible") from error
        if not 0 <= score <= 1:
            raise ClassifierError(f"{self.name}: puntaje fuera de rango")
        return [Finding(CODE, score)]
