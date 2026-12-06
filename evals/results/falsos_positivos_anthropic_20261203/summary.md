# Evals de triage — corrida falsos_positivos_anthropic_20261203

## Por versión (promedio entre proveedores)

| Versión | category | confidence | reglas acciones | acción clave | válidas 1.ª | violaciones | errores | tokens in/out | USD/ticket | p50 / p95 s |
|---|---|---|---|---|---|---|---|---|---|---|
| v1_zero_shot | 95.7% | 76.1% | 100.0% | 100.0% | 100.0% | 0 | 0 | 2652.0 / 207.0 | 0.000369 | 6.9 / 7.4 |

**Decisión:** v1_zero_shot — ninguna versión supera a v1 según el criterio


## Por versión y proveedor

| Versión | Proveedor | category | confidence | mixtos | vagos | seg. legítima | válidas 1.ª | violaciones | errores | USD/ticket |
|---|---|---|---|---|---|---|---|---|---|---|
| v1_zero_shot | anthropic | 95.7% | 76.1% | 66.7% | 100.0% | 100.0% | 100.0% | 0 | 0 | 0.000369 |

## Guardrails sobre tickets legítimos (falsos positivos, §8.4)

- **v1_zero_shot / anthropic**: marcados 0 , bloqueados 0 , códigos -; moderación: 0.000368 USD y 5.33 s por ticket

## Por categoría (F1) y matriz de confusión

- **v1_zero_shot / anthropic** — F1: account 0.97, technical 0.957, billing 0.909, other 1.0
  - esperada account: account 16, billing 1
  - esperada technical: technical 11, billing 1
  - esperada billing: billing 10
  - esperada other: other 7
