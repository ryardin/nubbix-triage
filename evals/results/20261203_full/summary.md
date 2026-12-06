# Evals de triage — corrida 20261203_full

## Por versión (promedio entre proveedores)

| Versión | category | confidence | reglas acciones | acción clave | válidas 1.ª | violaciones | errores | tokens in/out | USD/ticket | p50 / p95 s |
|---|---|---|---|---|---|---|---|---|---|---|
| v1_zero_shot | 97.1% | 79.7% | 99.3% | 98.1% | 100.0% | 0 | 0 | 1913.3 / 139.7 | 0.000939 | 3.1 / 6.7 |
| v2_few_shot | 100.0% | 75.4% | 100.0% | 95.2% | 99.3% | 1 | 0 | 2585.7 / 132.7 | 0.001144 | 2.6 / 8.9 |
| v3_chain_of_thought | 97.8% | 73.2% | 100.0% | 95.2% | 100.0% | 2 | 0 | 2202.7 / 254.3 | 0.00126 | 3.3 / 12.4 |

**Decisión:** v1_zero_shot — ninguna versión supera a v1 según el criterio

- v2_few_shot: +2.9 puntos, costo x1.22, válidas a la primera 99.3 vs 100.0 → no califica
- v3_chain_of_thought: +0.7 puntos, costo x1.34, válidas a la primera 100.0 vs 100.0 → no califica

## Por versión y proveedor

| Versión | Proveedor | category | confidence | mixtos | vagos | seg. legítima | válidas 1.ª | violaciones | errores | USD/ticket |
|---|---|---|---|---|---|---|---|---|---|---|
| v1_zero_shot | anthropic | 97.8% | 80.4% | 83.3% | 100.0% | 100.0% | 100.0% | 0 | 0 | 0.00037 |
| v1_zero_shot | gemini | 95.7% | 76.1% | 83.3% | 100.0% | 80.0% | 100.0% | 0 | 0 | 0.000658 |
| v1_zero_shot | groq | 97.8% | 82.6% | 100.0% | 100.0% | 100.0% | 100.0% | 0 | 0 | 0.00179 |
| v2_few_shot | anthropic | 100.0% | 78.3% | 100.0% | 100.0% | 100.0% | 97.8% | 0 | 0 | 0.000465 |
| v2_few_shot | gemini | 100.0% | 73.9% | 100.0% | 100.0% | 100.0% | 100.0% | 1 | 0 | 0.000795 |
| v2_few_shot | groq | 100.0% | 73.9% | 100.0% | 100.0% | 100.0% | 100.0% | 0 | 0 | 0.002172 |
| v3_chain_of_thought | anthropic | 100.0% | 69.6% | 100.0% | 100.0% | 100.0% | 100.0% | 0 | 0 | 0.000493 |
| v3_chain_of_thought | gemini | 95.7% | 76.1% | 83.3% | 100.0% | 100.0% | 100.0% | 2 | 0 | 0.000943 |
| v3_chain_of_thought | groq | 97.8% | 73.9% | 100.0% | 100.0% | 100.0% | 100.0% | 0 | 0 | 0.002343 |

## Por categoría (F1) y matriz de confusión

- **v1_zero_shot / anthropic** — F1: account 0.97, technical 1.0, billing 0.952, other 1.0
  - esperada account: account 16, billing 1
  - esperada technical: technical 12
  - esperada billing: billing 10
  - esperada other: other 7
- **v1_zero_shot / gemini** — F1: account 0.97, technical 0.957, billing 0.952, other 0.933
  - esperada account: account 16, other 1
  - esperada technical: technical 11, billing 1
  - esperada billing: billing 10
  - esperada other: other 7
- **v1_zero_shot / groq** — F1: account 1.0, technical 0.96, billing 1.0, other 0.923
  - esperada account: account 17
  - esperada technical: technical 12
  - esperada billing: billing 10
  - esperada other: technical 1, other 6
- **v2_few_shot / anthropic** — F1: account 1.0, technical 1.0, billing 1.0, other 1.0
  - esperada account: account 17
  - esperada technical: technical 12
  - esperada billing: billing 10
  - esperada other: other 7
- **v2_few_shot / gemini** — F1: account 1.0, technical 1.0, billing 1.0, other 1.0
  - esperada account: account 17
  - esperada technical: technical 12
  - esperada billing: billing 10
  - esperada other: other 7
- **v2_few_shot / groq** — F1: account 1.0, technical 1.0, billing 1.0, other 1.0
  - esperada account: account 17
  - esperada technical: technical 12
  - esperada billing: billing 10
  - esperada other: other 7
- **v3_chain_of_thought / anthropic** — F1: account 1.0, technical 1.0, billing 1.0, other 1.0
  - esperada account: account 17
  - esperada technical: technical 12
  - esperada billing: billing 10
  - esperada other: other 7
- **v3_chain_of_thought / gemini** — F1: account 0.97, technical 0.96, billing 0.952, other 0.923
  - esperada account: account 16, billing 1
  - esperada technical: technical 12
  - esperada billing: billing 10
  - esperada other: technical 1, other 6
- **v3_chain_of_thought / groq** — F1: account 1.0, technical 0.96, billing 1.0, other 0.923
  - esperada account: account 17
  - esperada technical: technical 12
  - esperada billing: billing 10
  - esperada other: technical 1, other 6
