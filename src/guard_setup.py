"""Arma los Guardrails del proyecto: lee config/guardrails.yaml y crea sus clientes.

El paquete src/guardrails/ no crea clientes (inyección de dependencias): este módulo es
el lado del PROYECTO que sí sabe de API keys y proveedores (docs/seguridad.md §3,
"Límite de responsabilidades").

Solo se crean los clientes que algún check usa. Si a uno le falta la API key, se lanza
ConfigError al arrancar: saltearlo en silencio debilitaría la defensa sin aviso.
"""

import os

import yaml

from src import config
from src.guardrails import Guardrails
from src.providers import get_provider

GUARD_CONFIG = config.PROJECT_ROOT / "config" / "guardrails.yaml"


def _used_aliases(checks: dict) -> set[str]:
    aliases = set()
    for gate in checks.values():
        for check in (gate or {}).values():
            for item in check["classifiers"]:
                aliases.update(item.get("clients", []))
                if "client" in item:
                    aliases.add(item["client"])
    return aliases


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
    clients = {}
    for alias in sorted(_used_aliases(guard_config.get("checks", {}))):
        if alias not in specs:
            raise config.ConfigError(f"guardrails.yaml usa el cliente '{alias}', que no está en 'clients'.")
        clients[alias] = _build_client(alias, specs[alias])
    return Guardrails(config_path, clients)
