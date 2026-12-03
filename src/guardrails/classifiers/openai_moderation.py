"""OpenAI Moderation API: contenido dañino (gratuita, no genera texto).

Recibe el cliente del SDK de OpenAI ya armado (inyección de dependencias). Devuelve un solo
hallazgo, con el código que le asigna el YAML según la compuerta (contenido_danino en la
entrada, respuesta_danina en la salida) y el puntaje más alto entre sus ~13 categorías.
Ver docs/seguridad.md §6.3.
"""

from src.guardrails.classifiers.base import Classifier, ClassifierError, Finding


class OpenAIModeration(Classifier):
    name = "openai_moderation"

    def __init__(self, client, model: str, code: str) -> None:
        super().__init__()
        self.client = client
        self.model = model
        self.code = code

    def classify(self, text: str) -> list[Finding]:
        try:
            response = self.client.moderations.create(model=self.model, input=text)
        except Exception as error:
            raise ClassifierError(f"{self.name}: {type(error).__name__}: {error}") from error
        scores = response.results[0].category_scores.model_dump(by_alias=True)
        top_category = max(scores, key=lambda name: scores[name] or 0.0)
        self.last_usage = []  # gratuita: no suma al costo
        return [Finding(self.code, float(scores[top_category] or 0.0), top_category)]
