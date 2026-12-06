"""Calibración de confidence: ¿a mayor confianza, más acierto de category?

confidence no es una probabilidad: describe el ticket (4 explícita, 3 deducida, 2 vago,
1 mixto) y sirve para enrutar. Este script mide si, además, anticipa el acierto. El 0 no
entra: lo pone la capa de seguridad en un bloqueo, no es una clasificación del modelo.

Lee los resultados guardados de una corrida de evals (sin llamar a ningún modelo).
Uso: python -m evals.calibracion [evals/results/<carpeta>]   (README §6)
"""

import json
import sys
from collections import defaultdict
from pathlib import Path

LEVELS = [4, 3, 2, 1]


def load(folder: Path) -> list[dict]:
    rows = []
    for path in sorted(folder.glob("*__*.jsonl")):
        provider, version = path.stem.split("__")
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["status"] == "ok":
                row["provider"], row["version"] = provider, version
                rows.append(row)
    return rows


def table(rows: list[dict], title: str) -> None:
    by_level = defaultdict(lambda: [0, 0])
    for row in rows:
        by_level[row["confidence"]][0] += 1
        by_level[row["confidence"]][1] += row["category"] == row["expected_category"]
    total = len(rows)
    print(f"\n### {title} ({total} respuestas)\n")
    print("| confidence | respuestas | % del total | acierto de category |")
    print("|---|---|---|---|")
    for level in LEVELS:
        n, hits = by_level.get(level, [0, 0])
        pct = f"{100 * hits / n:.1f} % ({hits}/{n})" if n else "—"
        print(f"| {level} | {n} | {100 * n / total:.1f} % | {pct} |")
    print("| 0 (bloqueo) | no aplica: no es una clasificación del modelo | | — |")


def errors_by_level(rows: list[dict]) -> None:
    """Dónde caen los errores de category, y qué tipo de ticket eran."""
    print("\n### Errores de category por nivel y tipo de ticket\n")
    errors = defaultdict(lambda: defaultdict(int))
    for row in rows:
        if row["category"] != row["expected_category"]:
            errors[row["confidence"]][row["type"]] += 1
    for level in LEVELS:
        detail = ", ".join(f"{t} {n}" for t, n in sorted(errors[level].items(), key=lambda x: -x[1]))
        print(f"- confidence {level}: {sum(errors[level].values())} errores ({detail or 'ninguno'})")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # tildes en la consola de Windows
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "evals/results/20261203_full")
    rows = load(folder)
    print(f"# Calibración de confidence — {folder.name}")
    table(rows, "Todas las versiones y proveedores")
    for version in sorted({r["version"] for r in rows}):
        table([r for r in rows if r["version"] == version], version)
    v1 = [r for r in rows if r["version"] == "v1_zero_shot"]
    for provider in sorted({r["provider"] for r in v1}):
        table([r for r in v1 if r["provider"] == provider], f"v1_zero_shot · {provider}")
    errors_by_level(rows)


if __name__ == "__main__":
    main()
