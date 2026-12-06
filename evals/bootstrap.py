"""Bootstrap: ¿las diferencias entre versiones son reales o pueden ser azar del dataset?

Se sortean TICKETS con reposición (46 por sorteo), cada uno con todas sus respuestas: las
de un mismo ticket no son independientes (si es difícil, lo es para todas las versiones).
La comparación es pareada: en cada sorteo, las dos versiones se miden sobre los mismos
tickets. La métrica es la del criterio de decisión: acierto promediado entre proveedores.

Si el intervalo del 95 % incluye el 0, la diferencia no se distingue del azar.

Con efecto techo, el bootstrap es optimista: si una versión nunca pierde contra la otra,
ningún sorteo puede inventar un caso en contra, y el intervalo casi no toca el 0 aunque la
diferencia salga de 4 respuestas. Por eso se informa también la prueba exacta de McNemar
sobre las respuestas discordantes (una acierta y la otra no, mismo ticket y proveedor).
Es aproximada: trata como independientes las respuestas de los 3 proveedores a un ticket.

Lee los resultados guardados de una corrida de evals (sin llamar a ningún modelo).
Uso: python -m evals.bootstrap [evals/results/<carpeta>]   (README §6)
"""

import json
import random
from math import comb
import sys
from collections import defaultdict
from pathlib import Path

ITERATIONS = 10_000
SEED = 20261203        # fija: el mismo resultado en cada ejecución
BASE = "v1_zero_shot"


def load(folder: Path) -> tuple[dict, list[str], list[str]]:
    """hits[(version, provider, ticket_id)] = (acertó category, acertó confidence)."""
    hits, versions, providers = {}, set(), set()
    for path in sorted(folder.glob("*__*.jsonl")):
        provider, version = path.stem.split("__")
        versions.add(version)
        providers.add(provider)
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            ok = row["status"] == "ok"   # un error cuenta como desacierto, igual que en el runner
            hits[(version, provider, row["id"])] = (
                ok and row["category"] == row["expected_category"],
                ok and row["confidence"] == row["expected_confidence"],
            )
    return hits, sorted(versions), sorted(providers)


def accuracy(hits: dict, version: str, providers: list[str], tickets: list[str], field: int) -> float:
    """Acierto promediado entre proveedores, sobre una lista de tickets (con repetidos)."""
    per_provider = [sum(hits[(version, p, t)][field] for t in tickets) / len(tickets) for p in providers]
    return 100 * sum(per_provider) / len(per_provider)


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def mcnemar(hits: dict, version: str, providers: list[str], tickets: list[str], field: int) -> tuple[int, int, float]:
    """(gana la otra, gana v1, p exacto a dos colas) sobre las respuestas discordantes."""
    wins = sum(hits[(version, p, t)][field] and not hits[(BASE, p, t)][field] for p in providers for t in tickets)
    losses = sum(hits[(BASE, p, t)][field] and not hits[(version, p, t)][field] for p in providers for t in tickets)
    n = wins + losses
    if n == 0:
        return wins, losses, 1.0
    tail = sum(comb(n, k) for k in range(min(wins, losses) + 1)) / 2**n
    return wins, losses, min(1.0, 2 * tail)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "evals/results/20261203_full")
    hits, versions, providers = load(folder)
    tickets = sorted({key[2] for key in hits})
    rng = random.Random(SEED)
    samples = [rng.choices(tickets, k=len(tickets)) for _ in range(ITERATIONS)]

    print(f"# Bootstrap — {folder.name}: {len(tickets)} tickets, {len(providers)} proveedores, "
          f"{ITERATIONS} sorteos (semilla {SEED})\n")
    print("| Comparación | Métrica | Diferencia observada | IC 95 % (bootstrap) | Sorteos con la otra > v1 "
          "| Discordantes (gana la otra / gana v1) | McNemar p |")
    print("|---|---|---|---|---|---|---|")
    for version in versions:
        if version == BASE:
            continue
        for field, name in ((0, "category"), (1, "confidence")):
            observed = accuracy(hits, version, providers, tickets, field) - accuracy(hits, BASE, providers, tickets, field)
            diffs = [accuracy(hits, version, providers, s, field) - accuracy(hits, BASE, providers, s, field)
                     for s in samples]
            low, high = percentile(diffs, 0.025), percentile(diffs, 0.975)
            better = 100 * sum(d > 0 for d in diffs) / len(diffs)
            wins, losses, p_value = mcnemar(hits, version, providers, tickets, field)
            print(f"| {version} − v1 | {name} | {observed:+.1f} pts | [{low:+.1f}, {high:+.1f}] | {better:.1f} % "
                  f"| {wins} / {losses} | {p_value:.3f} |")


if __name__ == "__main__":
    main()
