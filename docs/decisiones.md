# Registro de decisiones

Decisiones de diseño del triage, en orden cronológico: qué se decidió, qué se descartó y por qué. Las de seguridad (guardrails, canary, juez, moderación, métricas sin texto) están en [seguridad.md](seguridad.md); el resumen de todo, en el [README](../README.md).

Las fechas son las del plan de trabajo, que se llevó en un archivo local no versionado. Donde hay un commit que materializa la decisión, se indica.

---

## 2026-11-23 · Contrato de salida

Commit: `088f7c9` (contrato con Pydantic).

| Campo | Decisión | Por qué |
|---|---|---|
| `category` | Los 4 valores de la consigna, sin agregar `unknown`. `other` = no entra en ninguna | La consigna los fija; un quinto valor rompería a quien consume el JSON |
| Ticket con varios temas | Se elige **una** categoría por prioridad: `account` → `technical` → `billing` → `other` | Criterio "qué bloquea más al cliente": sin cuenta no puede usar nada; un cobro rara vez impide el uso |
| `confidence` | Entero de 1 a 4 sobre la **clasificación**, no sobre la calidad de la respuesta. 4 explícita · 3 deducida · 2 vago · 1 mixto | Una escala con criterios observables en el ticket (¿lo nombra?, ¿falta información?, ¿hubo desempate?) se puede etiquetar y medir. Un porcentaje "de confianza" del modelo no |
| Reglas de acción | confidence 1 → `escalate_to_human`; 2 → `request_more_info` | La confianza tiene que servir para algo: enrutar |
| `answer` | Obligatoria, 5 a 500 caracteres; en el prompt se pide en **oraciones** | Los LLM cuentan mal los caracteres; el límite duro lo controla Pydantic |
| `actions` | Lista cerrada de códigos en inglés, 1 a 3, agrupados por categoría pero **combinables** | Códigos fijos para que otro sistema los automatice; combinables porque un ticket mixto necesita acciones de dos categorías |
| Campos extra | Se rechazan y se reintenta | Un campo inventado es una respuesta que no cumple el contrato |
| Tipos | Modo permisivo de Pydantic (`"3"` → `3`) y espacios recortados | Menos reintentos por errores triviales; un `answer` de puros espacios igual falla |

**Limitación aceptada:** no se rechazan acciones repetidas.

---

## 2026-11-23 · Hipótesis de context engineering, fijadas antes de los resultados

Se escribieron antes de tener dataset y runner, para no acomodar el criterio a los números:

- **H1:** v1 acierta más que v2 en tickets mixtos (los ejemplos podrían sesgar).
- **H2:** v2 acierta más que v1 en total.
- **H3:** v2 cuesta alrededor de un 50 % más por llamada.
- **Criterio original:** v2 reemplaza a v1 solo si acierta al menos **7 puntos más** y cuesta **menos del doble**. Con el dataset previsto de 30 tickets, 1 ticket valía 3,3 puntos: el umbral pide unos 2 tickets de diferencia, para no decidir por un caso que puede ser casualidad.

Se amplió dos veces, siempre **antes** de correr los evals correspondientes:

- **2026-11-27, H4:** v3 acierta más en mixtos y vagos, a cambio de unas 2 veces más tokens de salida y más latencia.
- **2026-12-03, criterio para 3 versiones:**
  - v1 es la base; otra versión la reemplaza con +7 puntos de `category` y menos del doble de costo por ticket;
  - la métrica es el acierto **promediado entre los 3 proveedores**: 3 veces más casos y no depende de un solo modelo;
  - si v2 y v3 califican, gana la de más acierto; si la diferencia entre ellas es menor a un ticket, la más barata;
  - la elegida no puede tener menos respuestas válidas a la primera que v1.

---

## 2026-11-25 · Límites de la entrada

- Ticket vacío (o solo espacios) o de más de **2000 caracteres** → error claro **sin llamar al modelo**.
- Por qué: un ticket vacío no tiene nada que clasificar, y uno enorme cuesta tokens y amplía la superficie de ataque. 2000 caracteres cubren con holgura un ticket de soporte real.

## 2026-11-25 · Failover y parámetros de llamada

Commits: `511e41d`, `8064f89`.

- Si un proveedor falla, se pasa al siguiente (`gemini → groq → anthropic`). Es transparente: el JSON no cambia.
- Una respuesta que sigue sin cumplir el contrato después de los reintentos de validación **también** cambia de proveedor: otro modelo puede resolverlo.
- 1 reintento por error transitorio y timeout de 20 s: la llamada más lenta de las pruebas tardó unos 17 s.
- **Los evals no usan failover:** miden cada proveedor por separado. Con failover, un error de un proveedor quedaría tapado por la respuesta de otro.
- Se eliminó `DEFAULT_PROVIDER` del `.env`: el proveedor por defecto es el primero de `PROVIDER_ORDER`, una sola fuente de verdad.

## 2026-11-25 · `max_tokens` por proveedor

- Con 512 para todos, Anthropic cortó los 2 tickets mixtos: su razonamiento interno consumió 511 de los 512 tokens. Sin razonamiento usaba 232; con 2048, 757 y el JSON válido.
- Decisión: Gemini 2048, Groq 512 (su nivel gratuito limita la salida por minuto), Anthropic 2048.

---

## 2026-11-27 · Tool calling forzado

Commit: `398adaa`.

- El schema de la tool sale de `TriageResponse.model_json_schema()` y se **obliga** al modelo a llamarla.
- Descartado el "modo JSON": solo garantiza sintaxis, no el schema.
- Pydantic se mantiene: el proveedor controla la forma básica; nosotros, el contrato completo (largos, listas cerradas, reglas).
- Verificado en los 3 proveedores: aceptan el schema tal cual. Groq entrega los argumentos como string y Anthropic y Gemini como dict; el código lo normaliza.

## 2026-11-27 · Ejemplos de v2 como texto en el system

Commit: `0308bf2`.

- La técnica sigue siendo few-shot; cambia dónde viajan los ejemplos.
- Descartado: ejemplos como conversación previa. Con tool calling habría que fabricar llamadas falsas por proveedor, y Gemini exige una firma (`thought_signature`) en cada llamada del historial que los ejemplos inventados no tienen.
- Ventaja extra: si el sistema evolucionara a un chat, los ejemplos no se mezclan con la historia real del cliente.
- v1 y v2 difieren **solo** en la sección de ejemplos (verificado).

## 2026-11-27 · v3 chain-of-thought

Commit: `5a5e3fc`.

- **v3 = v1 + razonamiento** (no sale de v2): cada versión cambia una sola cosa respecto de v1.
- El razonamiento va en un campo `reasoning` **primero** en el schema de la tool: el modelo genera en orden, así que razona antes de decidir la categoría.
- Descartados:
  - texto libre antes de la tool: con la tool forzada, el modelo no escribe texto;
  - dos llamadas (razonar y después clasificar): doble costo y latencia;
  - el razonamiento nativo del modelo: es configuración, no prompt, y con la tool forzada Anthropic no razona.
- El contrato público sigue teniendo 4 campos: el pipeline valida con `TriageWithReasoning`, separa `reasoning` y devuelve el resto.
- Antes se había descartado el chain-of-thought porque chocaba con el contrato (JSON sin campos extra). El campo interno resolvió ese choque.

## 2026-11-27 · Errores tipados en lugar de una respuesta de relleno

Commit: `617ac14`.

- Descartado: devolver un JSON "de fallback" (por ejemplo, `other` con confianza baja) cuando fallan todos los proveedores. Motivos:
  - se ve igual que una respuesta exitosa: quien consume el servicio no se entera de que el sistema falló;
  - inventa datos que nadie analizó y que contaminan el enrutamiento y las estadísticas.
- Quien consume la CLI es el **sistema de tickets**, no el cliente final. Ese sistema decide qué ve el cliente y qué hacer con el ticket (cola manual, reintentar más tarde).
- Cada error tiene su código de salida (convención *sysexits*) y queda registrado en las métricas:
  - `ConsultaInvalidaError` (65): el error es del texto; no se reintenta. Equivale a un HTTP 400.
  - `ServicioNoDisponibleError` (69): ningún proveedor respondió; se puede reintentar más tarde.
  - `ContratoInvalidoError` (76): hubo respuestas, pero ninguna cumplió el contrato. Equivale a un HTTP 502.
  - Configuración y credenciales (78): falta una key o todas fueron rechazadas; hay que avisar a quien opera.
- La respuesta segura de los guardrails (`confidence 0`) **no** es un relleno: es una decisión deliberada sobre un ticket que sí se analizó, y lo marca para un humano.

---

## 2026-12-01 · Orden de construcción

- Primero el flujo mínimo de punta a punta (ticket → JSON válido), como pide la guía; después métricas, evals de triage, guardrails y evals de seguridad.
- El pipeline nació con `guard=None` opcional: así no hubo que reescribirlo al sumar los guardrails, y el mismo interruptor sirve para comparar prompts (con guardrails apagado, para cambiar una sola cosa a la vez) y para la ablación.
- Las mitigaciones que no dependen de los guardrails (neutralizar `</ticket>`, canary, reintentos sin texto del modelo, logs sin texto crudo) entraron en el pipeline desde el principio.
- **Riesgo previsto:** si los guardrails se alargaban, se recortaba primero Prompt Guard y después el juez de salida. No hizo falta recortar.

## 2026-12-03 · Prompts 1.1 y etiquetado del dataset, antes de los evals

- **Tres reglas nuevas** en la sección "Respuesta al cliente", idénticas en v1, v2 y v3:
  1. frases de plazo prohibidas, con ejemplos ("a la brevedad", "en 24 horas");
  2. no repetir datos sensibles y pedir que no se compartan;
  3. tickets ajenos a Nubbix → `other` y "solo puedo ayudar con Nubbix".

  Se agregaron antes de correr los evals, para que la comparación entre versiones no mezcle dos cambios.
- **Etiqueta de los tickets vagos:** se sigue la definición literal de cada categoría. "No me funciona" → `technical`; "Tengo un problema con la cuenta" → `account`; sin ninguna pista ("Necesito ayuda urgente") → `other`. Siempre con `confidence` 2. Hizo falta porque en las pruebas "No me funciona." dio `technical` en dos proveedores y `other` en otro.

---

## 2026-12-06 · Prueba en un clon limpio: Anthropic opcional también para el juez

Se clonó el repo desde GitHub en una carpeta aparte y se siguió el README como lo haría un evaluador.

- **Problema:** sin `ANTHROPIC_API_KEY`, la CLI salía con código 78. Anthropic está en la lista de respaldo del juez de los guardrails, y el armado exigía la key de todos los clientes. El README la declaraba opcional, y es el único proveedor pago.
- **Decisión:** distinguir dos tipos de cliente.
  - **Clasificador único** (Prompt Guard, Moderation API): sin key, sigue frenando al arrancar. Saltearlo dejaría un hueco en la defensa.
  - **Proveedor del juez:** sin key, se saltea con un aviso por stderr. La lista ya era un failover: se pierde un respaldo, no un clasificador. Si al juez no le queda ningún proveedor, frena.
- **Descartado:** solo corregir el README para declarar Anthropic obligatoria. Le pedía a un evaluador una key paga para probar el sistema por defecto.
- **Otros hallazgos de la misma prueba:**
  - el paso 8 del README usaba un `ticket.txt` que no existía: ahora lo crea;
  - `pip install` falla en Windows con rutas de más de unos 119 caracteres, por nombres largos dentro del SDK de Anthropic: quedó documentado en el §1;
  - la regla `promesa_de_plazo` no detecta "pronto": quedó como limitación (README §11), sin cambiar la política medida en los evals.

Diseño completo: [seguridad.md](seguridad.md), sección de configuración de los guardrails.
