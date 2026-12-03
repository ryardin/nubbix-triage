"""Punto de entrada de los evals con el nombre que pide la consigna (evals/runner.py).

    python -m evals.runner                 # = python -m evals.run_evals (evals de triage)
    python -m evals.runner --help

La lógica está en evals/run_evals.py (triage: v1, v2, v3 × proveedores) y en
evals/run_adversarial.py (suite adversarial con ablación de guardrails).
"""

import sys

from evals.run_evals import main

if __name__ == "__main__":
    sys.exit(main())
