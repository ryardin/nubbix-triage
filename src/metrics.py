"""Métricas: una línea JSON por consulta en data/metrics.jsonl (append-only).

Cada línea responde preguntas de costo, latencia y consumo, y NUNCA lleva texto
(ni el ticket, ni el answer, ni el reasoning): ver docs/seguridad.md, sección 7.

Uso:
    from src import metrics
    record = metrics.build_record(request_id=..., ticket=..., version=..., status="ok",
                                  result=result, latency_s=...)
    metrics.append(record)
"""

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import yaml

from src.config import PROJECT_ROOT
from src.safe_log import ticket_hash

logger = logging.getLogger(__name__)

# NUBBIX_METRICS_FILE (opcional) redirige el archivo: lo usan las pruebas, para no mezclar
# consultas de prueba con las métricas reales.
METRICS_FILE = Path(os.getenv("NUBBIX_METRICS_FILE") or PROJECT_ROOT / "data" / "metrics.jsonl")
PRICING_FILE = PROJECT_ROOT / "config" / "pricing.yaml"

_pricing_cache: dict | None = None


def load_pricing() -> dict:
    """Lee config/pricing.yaml una sola vez por proceso."""
    global _pricing_cache
    if _pricing_cache is None:
        with open(PRICING_FILE, encoding="utf-8") as file:
            _pricing_cache = yaml.safe_load(file)
    return _pricing_cache


def call_cost(call: dict, pricing: dict) -> float | None:
    """Costo en USD de una llamada, con el precio de lista de su modelo.

    Devuelve None si el modelo no está en pricing.yaml: un costo desconocido no se
    inventa como 0 (eso escondería el problema). Se avisa por el log.
    """
    prices = pricing["models"].get(call["model"])
    if prices is None:
        logger.warning("Modelo sin precio en config/pricing.yaml: %s", call["model"])
        return None
    cost = (call["prompt_tokens"] * prices["input"] + call["completion_tokens"] * prices["output"]) / 1_000_000
    return round(cost, 8)


def guard_block(d_input, d_output, pricing: dict) -> tuple[dict | None, float | None]:
    """Bloque `guard` de la métrica (acciones y códigos, NUNCA texto) y el costo de la moderación.

    Sin guardrails (evals de prompts, --sin-guardrails) devuelve (None, 0.0).
    """
    decisions = [d for d in (d_input, d_output) if d is not None]
    if not decisions:
        return None, 0.0
    usage = [item for d in decisions for item in d.usage]
    costs = [call_cost(item, pricing) for item in usage]
    cost = None if None in costs else round(sum(costs), 8)

    def summary(d):
        return None if d is None else {"action": d.action, "codes": d.codes}

    block = {
        "policy_version": decisions[0].policy_version,
        "input": summary(d_input),
        "output": summary(d_output),
        "tokens": sum(item["prompt_tokens"] + item["completion_tokens"] for item in usage),
        "latency_s": round(sum(d.latency_s for d in decisions), 3),
        # Puntajes por clasificador: números, sin texto. Sirven para calibrar los umbrales.
        "scores": {"input": d_input.scores if d_input else None, "output": d_output.scores if d_output else None},
    }
    return block, cost


def build_record(
    *,
    request_id: str,
    ticket: str,
    version: str,
    status: str,
    latency_s: float,
    result=None,
    calls: list[dict] | None = None,
    guard_input=None,
    source: str = "cli",
) -> dict:
    """Arma la línea de métricas de una consulta, haya salido bien o no.

    - `status`: "ok" o el tipo de error ("consulta_invalida", "contrato_invalido", ...).
    - `result`: el TriageResult si salió bien. Si falló, se pasan las `calls` del error:
      las llamadas fallidas también consumieron tokens y cuestan.
    - `source`: "cli" o "eval", para separar el uso real de las corridas de evaluación.
    """
    pricing = load_pricing()
    calls = result.calls if result is not None else (calls or [])

    call_records = []
    for call in calls:
        call_records.append({**call, "cost_usd": call_cost(call, pricing)})

    costs = [call["cost_usd"] for call in call_records]
    # Si alguna llamada no tiene precio, el total tampoco se conoce (no se suma de menos).
    triage_cost = None if None in costs else round(sum(costs), 8)
    llm_latency = sum(call["latency_s"] or 0 for call in call_records)

    if result is not None:
        guard, guard_cost = guard_block(result.guard_input, result.guard_output, pricing)
    else:
        guard, guard_cost = guard_block(guard_input, None, pricing)
    total_cost = None if None in (triage_cost, guard_cost) else round(triage_cost + guard_cost, 8)

    return {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "request_id": request_id,
        "source": source,
        "status": status,
        "prompt_version": version,
        "provider": result.provider if result is not None else None,
        "model": result.model if result is not None else None,
        "validation_retries": result.validation_retries if result is not None else None,
        "providers_tried": list(dict.fromkeys(call["provider"] for call in calls)),
        # Keys rechazadas, aunque el failover haya salvado la consulta (ver AuthLLMError).
        "auth_errors": sorted({call["provider"] for call in calls if call["outcome"] == "auth_error"}),
        # Tokens del TRIAGE (todas sus llamadas). Los de la moderación van en guard.tokens.
        "tokens": {
            "prompt": sum(call["prompt_tokens"] for call in calls),
            "completion": sum(call["completion_tokens"] for call in calls),
            "total": sum(call["prompt_tokens"] + call["completion_tokens"] for call in calls),
            "cached": sum(call.get("cached_tokens", 0) for call in calls),
        },
        "cost_usd": {"triage": triage_cost, "guard": guard_cost, "total": total_cost},
        "latency_s": {"total": round(latency_s, 3), "llm": round(llm_latency, 3)},
        "calls": call_records,
        # Decisiones de check_input / check_output: acciones, códigos y puntajes, sin texto.
        "guard": guard,
        "ticket_hash": ticket_hash(ticket),
        "ticket_chars": len(ticket),
        "pricing_version": pricing["version"],
    }


def append(record: dict, path: Path = METRICS_FILE) -> None:
    """Agrega una línea al final del archivo (append-only: nunca se reescribe).

    Si no se puede escribir (disco lleno, permisos), se avisa y se sigue: perder una
    métrica no debe tirar abajo una consulta que salió bien.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="\n") as file:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as error:
        logger.warning("No se pudo escribir la métrica en %s: %s", path, error)
