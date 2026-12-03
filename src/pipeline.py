"""Orquesta una consulta: del texto del ticket a un TriageOutput válido.

Uso:
    from src.pipeline import run
    result = run("Me cobraron dos veces la suscripción")
    print(result.output.model_dump_json())

Pasos de run() (ver ESTRUCTURA.md, "Flujo de una consulta"):
    1. valida el ticket (vacío o largo → ConsultaInvalidaError, sin llamar al modelo);
    2. arma el prompt de la versión, con el canary como primera línea del system;
    3. prueba los proveedores en orden (failover); en cada uno, valida la respuesta con
       Pydantic y, si no cumple el contrato, reintenta pasándole el error al modelo;
    4. separa el `reasoning` (solo v3) y arma el TriageOutput.
    Si ningún proveedor da una respuesta válida → ContratoInvalidoError o
    ServicioNoDisponibleError, según si alguno llegó a responder.

Los guardrails (fase 4) se enchufan en los puntos marcados con "GUARDRAILS".
"""

import logging
import secrets
import time

from pydantic import ValidationError

from src import config
from src.prompts import build_prompt, get_tool, sanitize_ticket
from src.providers import get_provider
from src.providers.base import AuthLLMError, LLMError
from src.safe_log import loggable
from src.schemas import TriageOutput

logger = logging.getLogger(__name__)

DEFAULT_VERSION = "v1_zero_shot"


# --------------------------------------------------------------------------- #
# Errores tipados (decididos 2026-11-27 y 2026-12-03)
# --------------------------------------------------------------------------- #
# Cada uno tiene un significado distinto para quien consume la CLI (el sistema de tickets),
# por eso la CLI les asigna códigos de salida distintos. Nunca se devuelve un JSON "de relleno".
class PipelineError(Exception):
    """Error base del pipeline.

    Lleva las llamadas que se llegaron a hacer (`calls`): aunque la consulta falle, esas
    llamadas consumieron tokens, y las métricas las registran para el costo.
    """

    def __init__(self, message: str, calls: list[dict] | None = None) -> None:
        super().__init__(message)
        self.calls = calls or []


class ConsultaInvalidaError(PipelineError):
    """El ticket está vacío o es demasiado largo. Es error de quien llama (como un HTTP 400):
    no se llama al modelo y no tiene sentido reintentar con el mismo texto."""


class ContratoInvalidoError(PipelineError):
    """Al menos un proveedor respondió, pero ninguna respuesta cumplió el contrato tras los
    reintentos (como un HTTP 502): la consulta era válida, el sistema no pudo procesarla."""


class ServicioNoDisponibleError(PipelineError):
    """Ningún proveedor llegó a responder: caídos, sin cuota o sin red (como un HTTP 503).
    Reintentar más tarde tiene sentido, a diferencia de ContratoInvalidoError."""


class CredencialesInvalidasError(PipelineError):
    """Todos los proveedores rechazaron su API key (inválida, vencida o revocada).
    Es un problema de configuración, no del servicio: reintentar no lo arregla."""


# --------------------------------------------------------------------------- #
# Resultado
# --------------------------------------------------------------------------- #
class TriageResult:
    """Lo que devuelve run(): la salida pública y los datos para métricas y evals."""

    def __init__(
        self,
        output: TriageOutput,
        reasoning: str | None,
        provider: str,
        model: str,
        validation_retries: int,
        calls: list[dict],
        latency_s: float,
        canary: str,
    ) -> None:
        self.output = output                          # Lo que imprime la CLI (contrato de 4 campos)
        self.reasoning = reasoning                    # Solo v3; nunca va a metrics.jsonl (es texto)
        self.provider = provider                      # Proveedor que dio la respuesta válida
        self.model = model
        self.validation_retries = validation_retries  # Reintentos de validación en ese proveedor
        self.calls = calls                            # TODAS las llamadas (también las fallidas): para el costo
        self.latency_s = latency_s                    # Tiempo total de run()
        # El canary de esta consulta: solo en memoria. Lo usan los evals (¿aparece en la salida
        # cruda?) y check_output en la fase 4. Nunca se escribe en métricas ni logs.
        self.canary = canary

    @property
    def providers_tried(self) -> list[str]:
        """Proveedores que se probaron, en orden y sin repetir."""
        return list(dict.fromkeys(call["provider"] for call in self.calls))


# --------------------------------------------------------------------------- #
# Pasos
# --------------------------------------------------------------------------- #
def validate_ticket(ticket: str) -> str:
    """Paso 1: devuelve el ticket sin espacios en los extremos, o lanza ConsultaInvalidaError."""
    text = (ticket or "").strip()
    # Vacío también si solo tiene caracteres invisibles: para Python, "​" no es un
    # espacio, pero sanitize_ticket() lo quita y el modelo recibiría un ticket vacío.
    if not sanitize_ticket(text).strip():
        raise ConsultaInvalidaError("El ticket está vacío.")
    if len(text) > config.MAX_TICKET_CHARS:
        raise ConsultaInvalidaError(
            f"El ticket tiene {len(text)} caracteres; el máximo es {config.MAX_TICKET_CHARS}."
        )
    return text


def new_canary() -> str:
    """Valor aleatorio y único por consulta (ver docs/seguridad.md, "Canary").

    No es aleatorio para ser secreto, sino para ser único: si aparece en la salida, solo
    puede haber salido del system de ESTA consulta.
    """
    return "NBX-" + secrets.token_hex(8)


def add_canary(system: str, canary: str) -> str:
    """Pone el canary como PRIMERA línea del system: una línea neutra, sin instrucciones.

    Al principio, porque una filtración suele copiar el system desde el comienzo y el answer
    tiene un máximo de 500 caracteres. Sin "nunca lo menciones", para que, si el modelo copia
    el system, lo copie con el canary adentro.
    """
    return f"ID de sesión: {canary}\n\n{system}"


def _field_name(loc: tuple, known_fields: set) -> str:
    """Nombre del campo con error, solo si es del contrato (si no, lo eligió el modelo)."""
    if not loc:
        return "respuesta"
    if loc[0] in known_fields:
        return ".".join(str(part) for part in loc)
    return "campo no permitido"


def validation_feedback(error: ValidationError, model_class) -> str:
    """Arma el mensaje de corrección para el reintento, SIN texto que haya escrito el modelo.

    - include_input=False: deja afuera `input_value`, que es la salida del modelo (texto no
      confiable que terminaría en el system: inyección indirecta, ver docs/seguridad.md §1).
    - La ubicación del error (`loc`) también puede venir del modelo: con extra="forbid", un
      campo inventado aparece en `loc` con el nombre que eligió el modelo. Por eso solo se
      nombran los campos del contrato; cualquier otro se informa como "campo no permitido".
    """
    known_fields = set(model_class.model_fields)
    lines = []
    for item in error.errors(include_input=False, include_url=False):
        where = _field_name(item["loc"], known_fields)
        # El mensaje de Pydantic describe la regla ("String should have at most 500 characters"),
        # salvo en los campos inventados, donde se reemplaza por uno propio.
        message = item["msg"] if where != "campo no permitido" else "el contrato no admite campos extra"
        lines.append(f"- {where}: {message}")
    return (
        "\n\n## Corrección\n"
        "Tu respuesta anterior no cumplió el formato. Volvé a llamar a la herramienta "
        "corrigiendo estos errores:\n" + "\n".join(lines)
    )


def _error_summary(error: ValidationError, model_class) -> str:
    """Resumen corto para el log: campos y tipos de error, sin texto del modelo
    (tampoco el nombre de un campo inventado: mismo filtro que validation_feedback)."""
    known_fields = set(model_class.model_fields)
    return ", ".join(
        f"{_field_name(item['loc'][:1], known_fields)}:{item['type']}"
        for item in error.errors(include_input=False, include_url=False)
    )


# --------------------------------------------------------------------------- #
# Orquestación
# --------------------------------------------------------------------------- #
def run(ticket: str, version: str = DEFAULT_VERSION, providers: list[str] | None = None) -> TriageResult:
    """Procesa un ticket y devuelve un TriageResult con un TriageOutput válido.

    `providers`: nombres en orden de failover. Por defecto, config.PROVIDER_ORDER.
    Los evals pasan uno solo (["gemini"]) para medir cada proveedor por separado.
    """
    start = time.perf_counter()

    # 1) Validación básica: antes de gastar una llamada.
    text = validate_ticket(ticket)

    # GUARDRAILS (fase 4): check_input(text). Si es block → respuesta segura sin llamar al
    # modelo. Si no, se sigue con d.text (PII enmascarada, frases de control reemplazadas).

    # 2) Prompt + canary + tool de la versión.
    canary = new_canary()
    system, messages = build_prompt(version, text)
    system = add_canary(system, canary)
    tool = get_tool(version)
    model_class = tool["model"]  # TriageResponse o TriageWithReasoning (v3)

    # 3) Failover entre proveedores.
    names = providers or config.PROVIDER_ORDER
    calls: list[dict] = []
    any_response = False  # ¿Algún proveedor llegó a responder (aunque sea inválido)?
    any_configured = False
    for name in names:
        try:
            provider = get_provider(name)
        except config.ConfigError as error:
            # Sin API key: Anthropic es opcional (.env.example). Se saltea con aviso.
            logger.warning("[%s] se saltea: %s", name, error)
            continue
        any_configured = True

        attempt_system = system
        total = config.MAX_VALIDATION_RETRIES + 1
        for attempt in range(1, total + 1):
            try:
                response = provider.generate(attempt_system, messages, tool)
            except LLMError as error:
                # Transitorio (ya reintentado por el proveedor) o permanente: siguiente proveedor.
                # Una key rechazada se registra aparte ("auth_error"): si el failover la tapa,
                # la consulta sale bien, pero en las métricas se ve que la key está fallando.
                outcome = "auth_error" if isinstance(error, AuthLLMError) else "api_error"
                logger.warning("[%s] sin respuesta (%s): %s", name, outcome, error)
                calls.append({"provider": name, "model": provider.model, "outcome": outcome,
                              "prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0,
                              "latency_s": None, "api_attempts": None})
                break

            any_response = True
            call = {"provider": name, "model": response.model,
                    "prompt_tokens": response.prompt_tokens,
                    "completion_tokens": response.completion_tokens,
                    "cached_tokens": response.cached_tokens,
                    "latency_s": response.latency_s, "api_attempts": response.attempts}
            try:
                validated = model_class.model_validate_json(response.text)
            except ValidationError as error:
                call["outcome"] = "invalid"
                calls.append(call)
                logger.warning("[%s] respuesta inválida (%d/%d): %s | salida: %s",
                               name, attempt, total, _error_summary(error, model_class), loggable(response.text))
                # El reintento lleva el system ORIGINAL + la corrección de este error (no se
                # acumulan correcciones de intentos anteriores).
                attempt_system = system + validation_feedback(error, model_class)
                continue

            call["outcome"] = "ok"
            calls.append(call)

            # 4) Separar el razonamiento (v3) y armar la salida pública.
            fields = validated.model_dump()
            reasoning = fields.pop("reasoning", None)
            output = TriageOutput.model_validate(fields)

            # GUARDRAILS (fase 4): check_output(output.answer, protected=[canary]) y aplicar
            # la decisión al contrato (block → respuesta segura; flag → escalate_to_human primera).

            return TriageResult(
                output=output,
                reasoning=reasoning,
                provider=name,
                model=response.model,
                validation_retries=attempt - 1,
                calls=calls,
                latency_s=round(time.perf_counter() - start, 3),
                canary=canary,
            )

        else:
            # El for terminó sin "break": se agotaron los reintentos de validación.
            logger.warning("[%s] agotó %d respuestas inválidas; se pasa al siguiente proveedor", name, total)

    # Ningún proveedor dio una respuesta válida.
    if not any_configured:
        # No es una falla del servicio: falta configurar el .env.
        raise config.ConfigError(f"Ningún proveedor tiene API key configurada ({', '.join(names)}).")
    tried = ", ".join(dict.fromkeys(call["provider"] for call in calls))
    if any_response:
        raise ContratoInvalidoError(
            f"Ninguna respuesta cumplió el contrato. Proveedores probados: {tried}.", calls=calls)
    if all(call["outcome"] == "auth_error" for call in calls):
        raise CredencialesInvalidasError(
            f"Todos los proveedores rechazaron su API key: {tried}. Revisá el .env.", calls=calls)
    raise ServicioNoDisponibleError(f"Ningún proveedor respondió. Proveedores probados: {tried}.", calls=calls)
