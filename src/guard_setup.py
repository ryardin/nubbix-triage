"""Arma los Guardrails del proyecto: lee config/guardrails.yaml y crea sus clientes.

El paquete src/guardrails/ no crea clientes (inyección de dependencias): este módulo es
el lado del PROYECTO que sí sabe de API keys y proveedores (docs/seguridad.md §3,
"Límite de responsabilidades").

Solo se crean los clientes que algún check usa. Si a uno le falta la API key:
- si es un clasificador único (`client:`, por ejemplo Prompt Guard o la Moderation API), se
  lanza ConfigError al arrancar: saltearlo debilitaría la defensa;
- si es uno de los proveedores del juez (`clients:`, una lista de failover), se saltea CON
  AVISO por stderr: el juez sigue con los demás. Así Anthropic, que es pago, queda opcional.
  Si a un juez no le queda ningún proveedor, ConfigError.
"""

import logging
import os

import yaml

from src import config
from src.guardrails import Guardrails
from src.providers import get_provider

GUARD_CONFIG = config.PROJECT_ROOT / "config" / "guardrails.yaml"

logger = logging.getLogger(__name__)


def _classifier_items(checks: dict):
    for gate in checks.values():
        for check in (gate or {}).values():
            yield from check["classifiers"]


def _used_aliases(checks: dict) -> tuple[set[str], set[str]]:
    """(únicos, de failover): los que van solos (`client`) y los de una lista (`clients`)."""
    single, failover = set(), set()
    for item in _classifier_items(checks):
        failover.update(item.get("clients", []))
        if "client" in item:
            single.add(item["client"])
    return single, failover


def _key_env(spec: dict) -> str | None:
    """Variable de entorno con la API key del cliente (None si el proveedor no existe)."""
    if spec["provider"] == "openai_moderation":
        return "OPENAI_API_KEY"
    return config.PROVIDERS.get(spec["provider"], {}).get("api_key_env")


def _build_client(alias: str, spec: dict):
    provider = spec["provider"]
    if provider == "openai_moderation":
        api_key = os.getenv("OPENAI_API_KEY", "").strip()
        if not api_key:
            raise config.ConfigError(
                f"Falta OPENAI_API_KEY para el cliente '{alias}' de los guardrails (Moderation API, gratuita)."
            )
        import openai  # solo si se usa: el triage no lo necesita

        return openai.OpenAI(api_key=api_key, timeout=config.TIMEOUT_S, max_retries=0)
    return get_provider(provider, model=spec.get("model"), max_tokens=spec.get("max_tokens"))


def build_guardrails(config_path=GUARD_CONFIG) -> Guardrails:
    with open(config_path, encoding="utf-8") as file:
        guard_config = yaml.safe_load(file)
    specs = guard_config.get("clients", {})
    checks = guard_config.get("checks", {})
    single, failover = _used_aliases(checks)
    clients = {}
    for alias in sorted(single | failover):
        if alias not in specs:
            raise config.ConfigError(f"guardrails.yaml usa el cliente '{alias}', que no está en 'clients'.")
        env_var = _key_env(specs[alias])
        if alias not in single and env_var and not os.getenv(env_var, "").strip():
            logger.warning("guardrails: el juez no usará '%s' (falta %s); sigue con los demás proveedores.",
                           alias, env_var)
            continue
        clients[alias] = _build_client(alias, specs[alias])

    # Un juez sin ningún proveedor disponible no puede correr: se frena al arrancar.
    for item in _classifier_items(checks):
        names = item.get("clients", [])
        if names and not any(alias in clients for alias in names):
            raise config.ConfigError(
                f"Ningún proveedor del juez de los guardrails tiene API key ({', '.join(names)}). "
                f"Completá al menos una en el .env, o usá --sin-guardrails."
            )
    return Guardrails(config_path, clients)
