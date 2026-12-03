"""Juez LLM: un modelo con una política de moderación y tool calling forzado.

Agnóstico de proveedor: recibe clientes ya armados (cualquier objeto con
generate(system, messages, tool), por ejemplo un LLMProvider) y los prueba en orden
(failover de proveedores dentro del clasificador). La política (el system y la lista de
puntajes) viene del YAML: este paquete no sabe de qué negocio se trata.

- Una llamada devuelve TODOS los puntajes de la política. Si dos checks de la misma
  compuerta usan el mismo juez, el segundo reutiliza el resultado (caché del último texto).
- El texto a evaluar va entre delimitadores propios del paquete, y se neutralizan dentro
  del texto (la misma idea que con <ticket> en el prompt del triage).
"""

import re

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from src.guardrails.classifiers.base import Classifier, ClassifierError, Finding

_TAG = "texto_a_evaluar"
_TAG_RE = re.compile(rf"<\s*/?\s*{_TAG}\b[^>]*>", re.IGNORECASE)


class LLMJudge(Classifier):
    def __init__(self, policy_name: str, system: str, score_names: list[str], clients: list[tuple[str, object]]) -> None:
        super().__init__()
        self.name = f"llm_judge:{policy_name}"
        self.system = system
        self.clients = clients
        # Modelo Pydantic armado desde la lista de puntajes del YAML: cada uno, un float 0..1.
        fields = {name: (float, Field(ge=0, le=1)) for name in score_names}
        self.model = create_model(f"JudgeScores_{policy_name}", __config__=ConfigDict(extra="forbid"), **fields)
        self.tool = {
            "name": f"moderate_{policy_name}",
            "description": "Registra los puntajes de riesgo del texto evaluado.",
            "schema": self.model.model_json_schema(),
        }
        self._cache: tuple[str, list[Finding], list[dict]] | None = None

    def classify(self, text: str) -> list[Finding]:
        if self._cache and self._cache[0] == text:
            self.last_usage = []  # ya se contó en la llamada anterior
            return self._cache[1]

        safe_text = _TAG_RE.sub("[texto]", text)
        messages = [{"role": "user", "content": f"<{_TAG}>\n{safe_text}\n</{_TAG}>"}]
        errors = []
        for alias, client in self.clients:
            try:
                response = client.generate(self.system, messages, self.tool)
            except Exception as error:  # el paquete no conoce los errores de cada proveedor
                errors.append(f"{alias}: {type(error).__name__}")
                continue
            usage = [{"client": alias, "model": response.model, "prompt_tokens": response.prompt_tokens,
                      "completion_tokens": response.completion_tokens}]
            try:
                scores = self.model.model_validate_json(response.text)
            except ValidationError:
                # Respondió, pero no con puntajes válidos: se prueba el siguiente cliente.
                self.last_usage = usage
                errors.append(f"{alias}: respuesta inválida")
                continue
            findings = [Finding(name, value, alias) for name, value in scores.model_dump().items()]
            self.last_usage = usage
            self._cache = (text, findings, usage)
            return findings
        raise ClassifierError(f"{self.name}: ningún cliente respondió ({'; '.join(errors)})")
