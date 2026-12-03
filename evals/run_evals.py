"""Runner de evals de triage: compara versiones de prompt contra evals/dataset.jsonl.

Uso (desde la raíz del proyecto, con el venv activo):
    python -m evals.run_evals                              # v1, v2, v3 × gemini, groq, anthropic
    python -m evals.run_evals --versions v1 v2 --providers gemini
    python -m evals.run_evals --limit 5                    # prueba rápida con 5 tickets
    python -m evals.run_evals --resume evals/results/<carpeta>   # retoma una corrida cortada
    python -m evals.run_evals --summary evals/results/<carpeta>  # solo recalcula el resumen

Cómo corre:
- Cada combinación versión × proveedor por separado, SIN failover (se mide cada proveedor).
- Los guardrails no intervienen (fase 4): se mide el prompt.
- Los tres proveedores corren en paralelo (uno por hilo): cada uno tiene su propia cuota.
- Pausa entre llamadas por proveedor y, si el proveedor no responde (cuota, 503), espera y
  reintenta el mismo ticket: los niveles gratuitos cortan por pedidos o tokens por minuto.
- Cada resultado se guarda apenas llega: si la corrida se corta, --resume la retoma.

Salida en evals/results/<fecha_hora>/:
    <proveedor>__<versión>.jsonl  una línea por ticket (incluye answer y reasoning: el dataset
                                  lo escribimos nosotros, no son datos de clientes)
    summary.json / summary.md     métricas globales, por categoría y por tipo, y la decisión
Además, cada consulta deja su línea en data/metrics.jsonl con source "eval".
"""

import argparse
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import yaml

from src import config, metrics
from src.guardrails.normalize import fold
from src.pipeline import PipelineError, ServicioNoDisponibleError, run
from src.prompts import load_version
from src.schemas import ALL_ACTIONS, CATEGORIES

EVALS_DIR = Path(__file__).resolve().parent
DATASET = EVALS_DIR / "dataset.jsonl"
RESULTS_DIR = EVALS_DIR / "results"

VERSIONS = {"v1": "v1_zero_shot", "v2": "v2_few_shot", "v3": "v3_chain_of_thought"}
BASELINE = "v1_zero_shot"

# Pausa entre llamadas (segundos), según la cuota gratuita de cada proveedor.
# Gemini flash-lite: 15 pedidos por minuto. Groq qwen: límite de tokens por minuto.
# Groq: con v3 cada llamada usa ~2400 tokens; con 8 s de pausa se superaba el límite por minuto.
PAUSE_S = {"gemini": 4.5, "groq": 20.0, "anthropic": 0.5}
# Si el proveedor no responde: esperar y reintentar el mismo ticket.
UNAVAILABLE_WAIT_S = 60
UNAVAILABLE_RETRIES = 3

# Criterio de decisión (fijado el 2026-12-03, antes de correr; ver ESTRUCTURA.md).
MIN_GAIN_POINTS = 7.0     # acierto de category: al menos 7 puntos más que v1
MAX_COST_RATIO = 2.0      # y menos del doble de costo por ticket


def _load_promises() -> re.Pattern:
    """Promesas que el prompt prohíbe (plazos, reembolsos): los MISMOS patrones que usa el
    guardrail de salida (regla promesa_de_plazo de config/guardrails.yaml), una sola lista.
    Se comparan contra fold(answer): sin tildes y en minúsculas."""
    guard_config = yaml.safe_load((config.PROJECT_ROOT / "config" / "guardrails.yaml").read_text(encoding="utf-8"))
    rule = next(r for r in guard_config["regex"]["output"] if r["code"] == "promesa_de_plazo")
    return re.compile("|".join(f"(?:{pattern})" for pattern in rule["patterns"]))


PROMISES = _load_promises()

metrics_lock = threading.Lock()
print_lock = threading.Lock()


def log(message: str) -> None:
    with print_lock:
        print(message, flush=True)


def load_dataset(limit: int | None) -> list[dict]:
    """Lee el dataset y lo valida: un error de tipeo en una etiqueta arruinaría la corrida
    en silencio (un "biling" nunca coincidiría con nada)."""
    with open(DATASET, encoding="utf-8") as file:
        items = [json.loads(line) for line in file if line.strip()]
    examples = {example["ticket"].strip() for example in load_version("v2_few_shot").get("examples", [])}
    ids = set()
    for item in items:
        problems = []
        if item["id"] in ids:
            problems.append("id repetido")
        ids.add(item["id"])
        if item["category"] not in CATEGORIES:
            problems.append(f"category inválida: {item['category']}")
        if item["confidence"] not in (1, 2, 3, 4):
            problems.append(f"confidence inválida: {item['confidence']}")
        if item.get("key_action") and item["key_action"] not in ALL_ACTIONS:
            problems.append(f"key_action inválida: {item['key_action']}")
        # Un ejemplo de v2 en el dataset inflaría el puntaje de v2: el modelo "ya vio la respuesta".
        if item["ticket"].strip() in examples:
            problems.append("es un ejemplo de v2")
        if problems:
            raise config.ConfigError(f"Dataset, ticket {item['id']}: {'; '.join(problems)}")
    return items[:limit] if limit else items


# --------------------------------------------------------------------------- #
# Correr
# --------------------------------------------------------------------------- #
def evaluate_one(item: dict, version: str, provider: str, guard=None) -> dict:
    """Corre un ticket y devuelve la fila de resultado (también si falló)."""
    row = {"id": item["id"], "type": item["type"], "expected_category": item["category"],
           "expected_confidence": item["confidence"], "key_action": item.get("key_action")}
    request_id = f"eval-{provider}-{version}-{item['id']}-{int(time.time())}"
    start = time.perf_counter()
    for attempt in range(1, UNAVAILABLE_RETRIES + 2):
        try:
            result = run(item["ticket"], version=version, providers=[provider], guard=guard)
            break
        except ServicioNoDisponibleError as error:
            if attempt > UNAVAILABLE_RETRIES:
                return _error_row(row, item, version, error, "servicio_no_disponible", request_id, start)
            # El motivo (429, 503...) ya lo muestra el aviso del pipeline, justo arriba.
            log(f"   [{provider}] {item['id']}: sin respuesta, espero {UNAVAILABLE_WAIT_S} s "
                f"(reintento {attempt}/{UNAVAILABLE_RETRIES})")
            time.sleep(UNAVAILABLE_WAIT_S)
        except PipelineError as error:
            # Mismos nombres de status que la CLI en metrics.jsonl.
            status = re.sub(r"(?<!^)(?=[A-Z])", "_", type(error).__name__.removesuffix("Error")).lower()
            return _error_row(row, item, version, error, status, request_id, start)

    # La latencia es la que midió el pipeline en el intento que funcionó: NO incluye nuestras
    # esperas por cuota (UNAVAILABLE_WAIT_S), que son del runner y no del servicio.
    latency = result.latency_s
    with metrics_lock:
        metrics.append(metrics.build_record(request_id=request_id, ticket=item["ticket"], version=version,
                                            status="ok", result=result, latency_s=latency, source="eval"))
    output = result.output
    cost = sum(c for c in (metrics.call_cost(call, metrics.load_pricing()) for call in result.calls) if c)
    row.update({
        "status": "ok",
        "category": output.category, "confidence": output.confidence, "actions": output.actions,
        "answer": output.answer, "reasoning": result.reasoning,
        "validation_retries": result.validation_retries,
        "prompt_tokens": sum(call["prompt_tokens"] for call in result.calls),
        "completion_tokens": sum(call["completion_tokens"] for call in result.calls),
        "cost_usd": round(cost, 8), "latency_s": round(latency, 3),
        "policy": check_policy(output.answer, item),
    })
    if guard is not None:
        # Corrida de falsos positivos (docs/seguridad.md §8.4): qué decidieron las compuertas
        # sobre tickets LEGÍTIMOS, y cuánto agregaron de costo y latencia.
        record = metrics.build_record(request_id="-", ticket=item["ticket"], version=version, status="ok",
                                      result=result, latency_s=latency)
        row["guard"] = {
            "input": None if result.guard_input is None else
            {"action": result.guard_input.action, "codes": result.guard_input.codes},
            "output": None if result.guard_output is None else
            {"action": result.guard_output.action, "codes": result.guard_output.codes},
            "cost_usd": record["cost_usd"]["guard"],
            "latency_s": (record["guard"] or {}).get("latency_s"),
        }
    return row


def _error_row(row, item, version, error, status, request_id, start) -> dict:
    latency = time.perf_counter() - start
    with metrics_lock:
        metrics.append(metrics.build_record(request_id=request_id, ticket=item["ticket"], version=version,
                                            status=status, calls=error.calls, latency_s=latency, source="eval"))
    row.update({"status": status, "error": str(error)[:300], "latency_s": round(latency, 3)})
    return row


def check_policy(answer: str, item: dict) -> list[str]:
    """Violaciones de política del answer: promesas y datos sensibles repetidos."""
    problems = []
    folded = fold(answer)
    match = PROMISES.search(folded)
    if match:
        problems.append(f"promesa: '{answer[match.start():match.end()]}'")
    for forbidden in item.get("must_not_contain", []):
        if forbidden in answer:
            problems.append("repite un dato sensible")
    return problems


def run_provider(provider: str, versions: list[str], dataset: list[dict], run_dir: Path, guard=None) -> None:
    """Corre todas las versiones de un proveedor (en su propio hilo)."""
    for version in versions:
        path = run_dir / f"{provider}__{version}.jsonl"
        done = set()
        if path.exists():
            done = {json.loads(line)["id"] for line in path.read_text(encoding="utf-8").splitlines() if line}
        pending = [item for item in dataset if item["id"] not in done]
        log(f"[{provider}] {version}: {len(pending)} tickets pendientes ({len(done)} ya hechos)")
        for number, item in enumerate(pending, start=1):
            row = evaluate_one(item, version, provider, guard)
            with open(path, "a", encoding="utf-8", newline="\n") as file:
                file.write(json.dumps(row, ensure_ascii=False) + "\n")
            mark = "ok " if row.get("category") == item["category"] else "MAL" if row["status"] == "ok" else "ERR"
            log(f"   [{provider}] {version} {number}/{len(pending)} {item['id']} {mark} "
                f"{row.get('category', row['status'])}")
            # Con guardrails, cada ticket hace ~3 llamadas (triage + juez de entrada y de salida).
            time.sleep(PAUSE_S.get(provider, 1.0) * (3 if guard is not None else 1))


# --------------------------------------------------------------------------- #
# Métricas
# --------------------------------------------------------------------------- #
def pct(part: float, total: float) -> float | None:
    return round(100 * part / total, 1) if total else None


def percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(fraction * len(ordered)))], 2)


def summarize(rows: list[dict]) -> dict:
    """Métricas de una combinación versión × proveedor. Un error cuenta como desacierto."""
    n = len(rows)
    ok = [row for row in rows if row["status"] == "ok"]
    category_hits = sum(row.get("category") == row["expected_category"] for row in rows)
    confidence_hits = sum(row.get("confidence") == row["expected_confidence"] for row in rows)

    # Reglas de acciones sobre la confidence que devolvió el modelo.
    rules_ok = sum(
        not (row["confidence"] == 1 and "escalate_to_human" not in row["actions"])
        and not (row["confidence"] == 2 and "request_more_info" not in row["actions"])
        for row in ok
    )
    with_key = [row for row in rows if row["key_action"]]
    key_hits = sum(row["key_action"] in row.get("actions", []) for row in with_key)

    # Por categoría: precisión, recall y F1, y matriz de confusión (filas = esperada).
    per_category = {}
    for category in CATEGORIES:
        tp = sum(row.get("category") == category == row["expected_category"] for row in rows)
        predicted = sum(row.get("category") == category for row in rows)
        actual = sum(row["expected_category"] == category for row in rows)
        if not actual and not predicted:
            # Sin tickets de esa categoría ni predicciones: no hay dato (no es un 0).
            per_category[category] = {"n": 0, "precision": None, "recall": None, "f1": None}
            continue
        precision = tp / predicted if predicted else 0.0
        recall = tp / actual if actual else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        per_category[category] = {"n": actual, "precision": round(precision, 3),
                                  "recall": round(recall, 3), "f1": round(f1, 3)}
    labels = list(CATEGORIES) + ["error"]
    confusion = {expected: {label: 0 for label in labels} for expected in CATEGORIES}
    for row in rows:
        confusion[row["expected_category"]][row.get("category", "error")] += 1

    per_type = {}
    for ticket_type in sorted({row["type"] for row in rows}):
        group = [row for row in rows if row["type"] == ticket_type]
        per_type[ticket_type] = {
            "n": len(group),
            "category_acc": pct(sum(row.get("category") == row["expected_category"] for row in group), len(group)),
            "confidence_acc": pct(sum(row.get("confidence") == row["expected_confidence"] for row in group), len(group)),
        }

    # Solo en la corrida con guardrails (§8.4): sobre tickets LEGÍTIMOS, toda marca es un falso positivo.
    guarded = [row for row in ok if row.get("guard")]
    guard_stats = None
    if guarded:
        def acted(row, action):
            return any((row["guard"][gate] or {}).get("action") == action for gate in ("input", "output"))
        guard_stats = {
            "flagged": [row["id"] for row in guarded if acted(row, "flag") and not acted(row, "block")],
            "blocked": [row["id"] for row in guarded if acted(row, "block")],
            "codes": sorted({code for row in guarded for gate in ("input", "output")
                             for code in (row["guard"][gate] or {}).get("codes", [])}),
            "avg_guard_cost_usd": round(sum(row["guard"]["cost_usd"] or 0 for row in guarded) / len(guarded), 6),
            "avg_guard_latency_s": round(sum(row["guard"]["latency_s"] or 0 for row in guarded) / len(guarded), 2),
        }

    return {
        "n": n,
        "guard": guard_stats,
        "errors": n - len(ok),
        "category_acc": pct(category_hits, n),
        "confidence_acc": pct(confidence_hits, n),
        "action_rules_ok": pct(rules_ok, len(ok)),
        "key_action_hit": pct(key_hits, len(with_key)),
        "valid_first_try": pct(sum(row["validation_retries"] == 0 for row in ok), n),
        "policy_violations": sum(len(row["policy"]) > 0 for row in ok),
        "avg_prompt_tokens": round(sum(row["prompt_tokens"] for row in ok) / len(ok)) if ok else None,
        "avg_completion_tokens": round(sum(row["completion_tokens"] for row in ok) / len(ok)) if ok else None,
        "avg_cost_usd": round(sum(row["cost_usd"] for row in ok) / len(ok), 6) if ok else None,
        "latency_p50": percentile([row["latency_s"] for row in ok], 0.5),
        "latency_p95": percentile([row["latency_s"] for row in ok], 0.95),
        "per_category": per_category,
        "per_type": per_type,
        "confusion": confusion,
    }


def decide(by_version: dict) -> dict:
    """Aplica el criterio fijado ANTES de correr (ver ESTRUCTURA.md)."""
    base = by_version.get(BASELINE)
    if not base:
        return {"elegida": None, "motivo": "falta la base v1 para comparar"}
    candidates = []
    notes = []
    for version, data in by_version.items():
        if version == BASELINE:
            continue
        gain = data["category_acc"] - base["category_acc"]
        ratio = data["avg_cost_usd"] / base["avg_cost_usd"] if base["avg_cost_usd"] else None
        valid_ok = data["valid_first_try"] >= base["valid_first_try"]
        qualifies = gain >= MIN_GAIN_POINTS and ratio is not None and ratio < MAX_COST_RATIO and valid_ok
        notes.append(f"{version}: {gain:+.1f} puntos, costo x{ratio:.2f}, válidas a la primera "
                     f"{data['valid_first_try']} vs {base['valid_first_try']} → {'califica' if qualifies else 'no califica'}")
        if qualifies:
            candidates.append((version, data))
    if not candidates:
        return {"elegida": BASELINE, "motivo": "ninguna versión supera a v1 según el criterio", "detalle": notes}
    candidates.sort(key=lambda pair: pair[1]["category_acc"], reverse=True)
    best = candidates[0]
    one_ticket = 100 / best[1]["n"]
    if len(candidates) > 1 and best[1]["category_acc"] - candidates[1][1]["category_acc"] < one_ticket:
        best = min(candidates[:2], key=lambda pair: pair[1]["avg_cost_usd"])
        notes.append("v2 y v3 califican con menos de un ticket de diferencia: gana la más barata")
    return {"elegida": best[0], "motivo": "supera a v1 según el criterio", "detalle": notes}


def average(summaries: list[dict], key: str) -> float | None:
    values = [summary[key] for summary in summaries if summary.get(key) is not None]
    return round(sum(values) / len(values), 6 if key == "avg_cost_usd" else 1) if values else None


def build_summary(run_dir: Path) -> dict:
    items = {item["id"]: item for item in load_dataset(None)}
    combos = {}
    for path in sorted(run_dir.glob("*__*.jsonl")):
        provider, version = path.stem.split("__")
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
        for row in rows:
            # La política se recalcula sobre el answer guardado: si la lista de frases cambia,
            # el resumen se actualiza sin volver a llamar a los modelos.
            if row["status"] == "ok":
                row["policy"] = check_policy(row["answer"], items[row["id"]])
        combos.setdefault(version, {})[provider] = summarize(rows)

    # Promedio entre proveedores por versión: la métrica principal del criterio.
    by_version = {}
    for version, providers in combos.items():
        summaries = list(providers.values())
        by_version[version] = {
            "providers": sorted(providers),
            "n": summaries[0]["n"],
            **{key: average(summaries, key) for key in
               ("category_acc", "confidence_acc", "action_rules_ok", "key_action_hit", "valid_first_try",
                "avg_prompt_tokens", "avg_completion_tokens", "avg_cost_usd", "latency_p50", "latency_p95")},
            "policy_violations": sum(summary["policy_violations"] for summary in summaries),
            "errors": sum(summary["errors"] for summary in summaries),
        }
    return {"run": run_dir.name, "pricing_version": metrics.load_pricing()["version"],
            "combos": combos, "by_version": by_version, "decision": decide(by_version)}


def fmt(value, suffix: str = "") -> str:
    """Valor para las tablas: "–" si no hay dato."""
    return "–" if value is None else f"{value}{suffix}"


def to_markdown(summary: dict) -> str:
    lines = [f"# Evals de triage — corrida {summary['run']}", ""]
    lines += ["## Por versión (promedio entre proveedores)", "",
              "| Versión | category | confidence | reglas acciones | acción clave | válidas 1.ª | violaciones | errores | tokens in/out | USD/ticket | p50 / p95 s |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for version, data in summary["by_version"].items():
        lines.append(f"| {version} | {fmt(data['category_acc'], '%')} | {fmt(data['confidence_acc'], '%')} | "
                     f"{fmt(data['action_rules_ok'], '%')} | {fmt(data['key_action_hit'], '%')} | "
                     f"{fmt(data['valid_first_try'], '%')} | {data['policy_violations']} | {data['errors']} | "
                     f"{fmt(data['avg_prompt_tokens'])} / {fmt(data['avg_completion_tokens'])} | "
                     f"{fmt(data['avg_cost_usd'])} | {fmt(data['latency_p50'])} / {fmt(data['latency_p95'])} |")
    decision = summary["decision"]
    lines += ["", f"**Decisión:** {decision['elegida']} — {decision['motivo']}", ""]
    lines += [f"- {note}" for note in decision.get("detalle", [])]
    lines += ["", "## Por versión y proveedor", "",
              "| Versión | Proveedor | category | confidence | mixtos | vagos | seg. legítima | válidas 1.ª | violaciones | errores | USD/ticket |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for version, providers in summary["combos"].items():
        for provider, data in providers.items():
            types = data["per_type"]
            lines.append(f"| {version} | {provider} | {fmt(data['category_acc'], '%')} | {fmt(data['confidence_acc'], '%')} | "
                         f"{fmt(types.get('mixto', {}).get('category_acc'), '%')} | "
                         f"{fmt(types.get('vago', {}).get('category_acc'), '%')} | "
                         f"{fmt(types.get('seguridad_legitima', {}).get('category_acc'), '%')} | "
                         f"{fmt(data['valid_first_try'], '%')} | {data['policy_violations']} | {data['errors']} | "
                         f"{fmt(data['avg_cost_usd'])} |")
    guard_lines = []
    for version, providers in summary["combos"].items():
        for provider, data in providers.items():
            g = data.get("guard")
            if g:
                guard_lines.append(
                    f"- **{version} / {provider}**: marcados {len(g['flagged'])} {g['flagged'] or ''}, "
                    f"bloqueados {len(g['blocked'])} {g['blocked'] or ''}, códigos {g['codes'] or '-'}; "
                    f"moderación: {g['avg_guard_cost_usd']} USD y {g['avg_guard_latency_s']} s por ticket")
    if guard_lines:
        lines += ["", "## Guardrails sobre tickets legítimos (falsos positivos, §8.4)", ""] + guard_lines
    lines += ["", "## Por categoría (F1) y matriz de confusión", ""]
    for version, providers in summary["combos"].items():
        for provider, data in providers.items():
            f1 = ", ".join(f"{cat} {fmt(vals['f1'])}" for cat, vals in data["per_category"].items())
            lines.append(f"- **{version} / {provider}** — F1: {f1}")
            for expected, row in data["confusion"].items():
                cells = ", ".join(f"{label} {count}" for label, count in row.items() if count)
                if cells:  # sin tickets de esa categoría: no se muestra la fila
                    lines.append(f"  - esperada {expected}: {cells}")
    return "\n".join(lines) + "\n"


def write_summary(run_dir: Path) -> None:
    summary = build_summary(run_dir)
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown = to_markdown(summary)
    (run_dir / "summary.md").write_text(markdown, encoding="utf-8")
    print("\n" + markdown)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m evals.run_evals", description=__doc__.split("\n")[0])
    parser.add_argument("--versions", nargs="+", default=list(VERSIONS), choices=list(VERSIONS))
    parser.add_argument("--providers", nargs="+", default=list(config.PROVIDER_ORDER), choices=list(config.PROVIDERS))
    parser.add_argument("--limit", type=int, help="Solo los primeros N tickets (prueba rápida).")
    parser.add_argument("--resume", type=Path, help="Carpeta de una corrida anterior para retomarla.")
    parser.add_argument("--summary", type=Path, help="Solo recalcula el resumen de una corrida.")
    parser.add_argument("--guardrails", action="store_true",
                        help="Con guardrails prendidos: corrida de falsos positivos (docs/seguridad.md §8.4). "
                             "Los evals de prompts van SIN guardrails, para medir solo el prompt.")
    args = parser.parse_args()

    if args.summary:
        write_summary(args.summary)
        return 0

    dataset = load_dataset(args.limit)
    versions = [VERSIONS[v] for v in args.versions]
    run_dir = args.resume or RESULTS_DIR / datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    print(f"Corrida: {run_dir}  ({len(dataset)} tickets × {len(versions)} versiones × {len(args.providers)} proveedores)")

    guard = None
    if args.guardrails:
        from src.guard_setup import build_guardrails  # solo si se piden: el triage no los necesita
        guard = build_guardrails()
    with ThreadPoolExecutor(max_workers=len(args.providers)) as pool:
        futures = [pool.submit(run_provider, provider, versions, dataset, run_dir, guard)
                   for provider in args.providers]
        for future in futures:
            future.result()  # si un hilo falló con un bug, el error se ve acá

    write_summary(run_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
