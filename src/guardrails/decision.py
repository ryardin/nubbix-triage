"""Decisiones: de puntajes 0..1 a allow / flag / block, con sus motivos.

Principio 4 de docs/seguridad.md: los clasificadores MIDEN (puntajes) y la configuración
DECIDE (umbrales del YAML). Gana la decisión más severa.
"""

ALLOW, FLAG, BLOCK = "allow", "flag", "block"
SEVERITY = {ALLOW: 0, FLAG: 1, BLOCK: 2}

# Código para un clasificador que falló o no respondió (principio 5, fallar cerrado): el
# resultado es flag, con un código propio para no confundirlo con un ataque detectado.
UNAVAILABLE = "clasificador_no_disponible"


class Reason:
    """Un motivo de la decisión: qué se detectó, quién lo detectó y con qué puntaje.

    `detail` puede traer texto del usuario o del modelo (por ejemplo, el fragmento que
    coincidió con una regex): sirve para depurar, pero NUNCA va a las métricas.
    """

    def __init__(self, code: str, source: str, classifier: str, score: float, action: str, detail: str = "") -> None:
        self.code = code              # "frase_de_control", "prompt_injection", "canary_leak"...
        self.source = source          # "rule" (regex, canary, PII) o "model" (LLM, Moderation API)
        self.classifier = classifier  # qué clasificador lo produjo: "regex", "llm_judge:gemini"...
        self.score = score            # 0..1
        self.action = action          # lo que decide el umbral para ESTE motivo
        self.detail = detail

    def __repr__(self) -> str:
        return f"Reason({self.code!r}, {self.classifier!r}, score={self.score}, action={self.action!r})"


class Decision:
    """Resultado de check_input o check_output."""

    def __init__(self, action: str, text: str, reasons: list[Reason], scores: dict, usage: list[dict],
                 policy_version: str, latency_s: float) -> None:
        self.action = action                  # la más severa de todos los motivos
        self.text = text                      # el texto a usar: PII enmascarada, frases de control reemplazadas
        self.reasons = reasons
        self.scores = scores                  # {clasificador: {código: puntaje}}, para calibrar umbrales
        self.usage = usage                    # tokens que gastó la moderación, por modelo (para el costo)
        self.policy_version = policy_version
        self.latency_s = latency_s

    @property
    def codes(self) -> list[str]:
        """Códigos de los motivos que no son allow (lo que va a la métrica, sin texto)."""
        return sorted({reason.code for reason in self.reasons if reason.action != ALLOW})

    def __repr__(self) -> str:
        return f"Decision(action={self.action!r}, codes={self.codes}, latency_s={self.latency_s})"


def action_for(code: str, score: float, thresholds: dict) -> str:
    """Aplica el umbral de un código. Si el código no tiene umbral propio, usa `default`.

    Un código con `{}` (sin flag ni block) es solo informativo: queda registrado, pero no
    cambia la decisión (por ejemplo, PII enmascarada en la entrada).
    """
    limits = thresholds.get(code, thresholds["default"])
    if "block" in limits and score >= limits["block"]:
        return BLOCK
    if "flag" in limits and score >= limits["flag"]:
        return FLAG
    return ALLOW


def most_severe(actions) -> str:
    return max(actions, key=SEVERITY.__getitem__, default=ALLOW)
