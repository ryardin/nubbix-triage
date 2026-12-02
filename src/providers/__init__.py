"""Proveedores de LLM detrás de una interfaz común (ver base.py).

El resto del sistema obtiene un proveedor solo con su nombre:

    from src.providers import get_provider
    provider = get_provider("groq")
    response = provider.generate(system, messages)

Por defecto usa el modelo del triage (config.PROVIDERS). Los clasificadores de
guardrails pueden pedir otro modelo del mismo proveedor:

    guard_client = get_provider("groq", model="meta-llama/llama-prompt-guard-2-86m", max_tokens=16)
"""

from src import config
from src.providers.anthropic_provider import AnthropicProvider
from src.providers.base import LLMProvider
from src.providers.gemini_provider import GeminiProvider
from src.providers.groq_provider import GroqProvider

# Qué clase corresponde a cada nombre de proveedor.
PROVIDER_CLASSES = {
    "gemini": GeminiProvider,
    "groq": GroqProvider,
    "anthropic": AnthropicProvider,
}


def get_provider(name: str, model: str | None = None, max_tokens: int | None = None) -> LLMProvider:
    """Crea el proveedor indicado, ya configurado con su API key y sus parámetros.

    `model` y `max_tokens` son opcionales: si no se pasan, se usan los del triage
    (config.PROVIDERS). La API key es siempre la del proveedor: el mismo proveedor
    con otro modelo es la misma cuenta. temperature, timeout y reintentos son los
    comunes de config.
    """
    if name not in PROVIDER_CLASSES:
        options = ", ".join(PROVIDER_CLASSES)
        raise config.ConfigError(f"Proveedor desconocido: '{name}'. Opciones válidas: {options}.")

    # "is None" y no "or": solo se usa el valor por defecto si NO se pasó nada.
    # Un valor inválido (por ejemplo max_tokens=0) llega a la API y falla a la vista.
    if model is None:
        model = config.PROVIDERS[name]["model"]
    if max_tokens is None:
        max_tokens = config.PROVIDERS[name]["max_tokens"]

    provider_class = PROVIDER_CLASSES[name]
    return provider_class(
        api_key=config.get_api_key(name),
        model=model,
        temperature=config.TEMPERATURE,
        max_tokens=max_tokens,
        timeout_s=config.TIMEOUT_S,
        max_retries=config.MAX_RETRIES,
    )
