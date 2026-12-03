"""Guardrails: moderación de entrada y salida, desacoplada del proyecto.

No importa nada de `src.*` fuera de este paquete y no sabe nada de Nubbix: patrones,
políticas del juez y umbrales vienen del YAML; los clientes de los modelos los arma quien
lo usa (inyección de dependencias). Diseño: docs/seguridad.md.
"""

from src.guardrails.decision import ALLOW, BLOCK, FLAG, Decision, Reason
from src.guardrails.guard import Guardrails, GuardrailsConfigError

__all__ = ["ALLOW", "BLOCK", "FLAG", "Decision", "Guardrails", "GuardrailsConfigError", "Reason"]
