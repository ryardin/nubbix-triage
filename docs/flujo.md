# Flujo completo de una consulta

Cuatro diagramas, de lo general a lo particular:

0. **Vista general**: qué le pasa a un ticket, sin detalles de implementación.
1. **Flujo completo**: de la línea de comandos al JSON, con todas las bifurcaciones y códigos de salida.
2. **Las compuertas de seguridad** por dentro: `check_input` y `check_output`.
3. **Secuencia** de una consulta normal en el tiempo: quién llama a quién.

Referencias: [README](../README.md) · [docs/seguridad.md](seguridad.md).

**Colores:** 🟦 CLI · 🟩 pipeline y prompt · 🟨 proveedores LLM · 🟥 seguridad · 🟪 métricas · ⬛ salida (códigos de salida).

---

## 0. Vista general

```mermaid
flowchart TD
    T(["Llega un ticket de soporte"])
    V{"¿El texto es válido?<br/>(no vacío, no demasiado largo)"}
    E1(["Error: consulta inválida"])
    CI{"Control de seguridad de entrada<br/>¿es un ataque?"}
    IA["La IA lee el ticket,<br/>lo clasifica y redacta una respuesta"]
    RES{"¿Algún proveedor de IA<br/>respondió bien?"}
    E2(["Error: servicio no disponible"])
    CO{"Control de seguridad de salida<br/>¿la respuesta es segura?"}
    OK["Respuesta para el agente de soporte:<br/>respuesta al cliente · categoría ·<br/>confianza · acciones sugeridas"]
    SEG["Respuesta segura y neutra<br/>+ derivar a un humano"]
    SOS["Se marca como sospechoso:<br/>se clasifica igual, pero<br/>primero derivar a un humano"]
    M[("Registro de métricas<br/>costo · tiempo · resultado<br/>(sin el texto del cliente)")]

    T --> V
    V -- no --> E1
    V -- sí --> CI
    CI -- "ataque claro" --> SEG
    CI -- "dudoso" --> SOS --> IA
    CI -- "normal" --> IA
    IA --> RES
    RES -- "no (se prueba otro<br/>proveedor antes de rendirse)" --> E2
    RES -- sí --> CO
    CO -- "no" --> SEG
    CO -- "sí" --> OK
    OK --> M
    SEG --> M
    E1 --> M
    E2 --> M

    classDef paso fill:#dcfce7,stroke:#15803d,color:#0b3d1f
    classDef seg fill:#fee2e2,stroke:#b91c1c,color:#450a0a
    classDef fin fill:#e5e7eb,stroke:#111827,color:#111827
    classDef met fill:#f3e8ff,stroke:#7e22ce,color:#3b0764
    class T,V,IA,RES,OK paso
    class CI,CO,SEG,SOS seg
    class E1,E2 fin
    class M met
```

---

## 1. Flujo completo

```mermaid
flowchart TD
    %% ================================================================ CLI
    subgraph CLI["1 · CLI — src/main.py"]
        direction TB
        A0(["python -m src.main 'ticket'<br/>-p v1/v2/v3 · --provider · --sin-guardrails · -v"])
        A1["import config.py<br/>carga .env · lee NUBBIX_ENV y LOG_RAW_TEXT"]
        A1E{"LOG_RAW_TEXT=true<br/>en production?"}
        A2["UTF-8 en stdin, stdout y stderr<br/>argparse"]
        A3["request_id = uuid4<br/>se agrega a cada línea de stderr"]
        A4{"GUARD_HASH_SALT<br/>tiene 32+ caracteres?"}
        A5["resolve_version<br/>v1 → v1_zero_shot"]
        A6["read_ticket<br/>argumento o entrada estándar"]
        A7{"--sin-guardrails?"}
        A8["build_guardrails · src/guard_setup.py<br/>lee config/guardrails.yaml<br/>crea SOLO los clientes que usan los checks<br/>Gemini · Anthropic · Groq PG y safeguard · OpenAI"]
        A0 --> A1 --> A1E
        A1E -- no --> A2 --> A3 --> A4
        A4 -- sí --> A5 --> A6 --> A7
        A7 -- no --> A8
    end

    %% ================================================================ PIPELINE: ENTRADA
    subgraph PIPE["2 · pipeline.run — src/pipeline.py"]
        direction TB
        P1["validate_ticket<br/>strip · sanitize_ticket para detectar 'solo invisibles'"]
        P1E{"vacío o más de<br/>2000 caracteres?"}
        P2{"hay guardrails?"}
        G1[["check_input · ver diagrama 2<br/>normaliza · clasificadores EN PARALELO<br/>umbrales → allow / flag / block<br/>d.text = PII enmascarada + frases reemplazadas"]]
        G1D{"decisión de entrada"}
        P3["text = d.text"]
        P1 --> P1E
        P1E -- no --> P2
        P2 -- sí --> G1 --> G1D
        G1D -- "allow / flag" --> P3
    end

    A7 -- sí --> P1
    A8 --> P1

    %% ================================================================ PROMPT
    subgraph PROMPT["3 · Armado del prompt — src/prompts.py"]
        direction TB
        R1["load_version: prompts/VERSION.yaml<br/>+ nubbix_context.yaml"]
        R2["reemplaza marcadores<br/>categorías, prioridad y acciones ← schemas.py<br/>ejemplos (solo v2)"]
        R3["sanitize_ticket<br/>1 · NFKC  2 · quita invisibles y control<br/>3 · etiqueta ticket → corchetes"]
        R4["mensaje user = ticket sanitizado<br/>entre las etiquetas ticket"]
        R5["new_canary: NBX- + 16 hex aleatorios<br/>add_canary: 1.ª línea del system<br/>'ID de sesión: NBX-…'"]
        R6["get_tool(version)<br/>triage o triage_with_reasoning (v3)<br/>schema = TriageResponse.model_json_schema"]
        R1 --> R2 --> R3 --> R4 --> R5 --> R6
    end

    P2 -- no --> R1
    P3 --> R1

    %% ================================================================ PROVEEDORES
    subgraph LLM["4 · Failover de proveedores y validación"]
        direction TB
        L0["para cada proveedor en orden<br/>--provider o PROVIDER_ORDER: gemini → groq → anthropic"]
        L1{"get_provider:<br/>hay API key?"}
        L1S["se saltea con aviso<br/>(Anthropic es opcional)"]
        L2["provider.generate(system, messages, tool)<br/>tool calling FORZADO"]
        L3["base.py: hasta 1 reintento<br/>backoff exponencial + jitter<br/>ante 429, 5xx, timeout o red"]
        L4{"respondió?"}
        L4A["AuthLLMError (401/403, Gemini 400)<br/>→ calls: outcome auth_error"]
        L4B["Transient agotado o Permanent<br/>→ calls: outcome api_error"]
        L5["Pydantic: tool.model.model_validate_json<br/>answer 5-500 · confidence 1-4<br/>categoría y acciones de listas cerradas"]
        L6{"cumple el contrato?"}
        L7["validation_feedback: system + sección Corrección<br/>SIN input_value · campos inventados<br/>= 'campo no permitido'"]
        L8{"quedan reintentos?<br/>máx. 2 = 3 respuestas"}
        L9["separa reasoning (v3)<br/>raw_output = TriageOutput"]
        L0 --> L1
        L1 -- no --> L1S --> L0
        L1 -- sí --> L2 --> L3 --> L4
        L4 -- "no, clave rechazada" --> L4A --> L0
        L4 -- "no, otro error" --> L4B --> L0
        L4 -- sí --> L5 --> L6
        L6 -- no --> L7 --> L8
        L8 -- sí --> L2
        L8 -- "no: siguiente proveedor" --> L0
        L6 -- sí --> L9
    end

    R6 --> L0

    %% ================================================================ SIN PROVEEDOR VÁLIDO
    subgraph FAIL["5 · Ningún proveedor dio una respuesta válida"]
        direction TB
        F1{"algún proveedor<br/>tenía API key?"}
        F2{"alguno llegó<br/>a responder?"}
        F3{"todas las fallas<br/>fueron auth_error?"}
        F1 -- sí --> F2
        F2 -- no --> F3
    end

    L0 -- "se agotaron los proveedores" --> F1

    %% ================================================================ SALIDA
    subgraph OUT["6 · Compuerta de salida y contrato"]
        direction TB
        O1{"hay guardrails?"}
        G2[["check_output · ver diagrama 2<br/>pasos fijos: PII y Luhn · textos protegidos<br/>(canary + títulos del system) · eco de control · promesas<br/>checks: OpenAI Moderation + juez de salida"]]
        O2{"decisión de salida"}
        O3["apply_guard<br/>PII en el answer → solo se enmascara el answer<br/>flag (entrada o salida) → escalate_to_human PRIMERA"]
        O4["salida = raw_output"]
        O1 -- sí --> G2 --> O2
        O2 -- "allow / flag" --> O3
        O1 -- no --> O4
    end

    L9 --> O1

    SAFE["safe_output<br/>answer fijo y neutro (no dice por qué)<br/>category other · confidence 0<br/>actions = escalate_to_human"]
    G1D -- block --> SAFE
    O2 -- "block: descarta los 4 campos" --> SAFE

    %% ================================================================ MÉTRICAS
    subgraph MET["7 · Métricas — src/metrics.py"]
        direction TB
        M1["build_record<br/>costo por llamada con config/pricing.yaml (null si falta el precio)<br/>tokens prompt, completion, total y cached · latencias<br/>calls (también las fallidas) · auth_errors<br/>bloque guard: acciones, códigos, puntajes, tokens<br/>ticket_hash = HMAC-SHA256 con sal · SIN TEXTO"]
        M2[("data/metrics.jsonl<br/>append-only · una línea por consulta")]
        M1 --> M2
    end

    O3 --> M1
    O4 --> M1
    SAFE --> M1

    %% ================================================================ CÓDIGOS DE SALIDA
    X0(["stdout: JSON TriageOutput<br/>exit 0"])
    X65(["stderr: consulta inválida<br/>exit 65"])
    X69(["stderr: servicio no disponible<br/>exit 69"])
    X76(["stderr: contrato inválido<br/>exit 76"])
    X78(["stderr: configuración / credenciales<br/>exit 78"])

    M2 -- "status ok" --> X0
    A1E -- sí --> X78
    A4 -- no --> X78
    P1E -- sí --> M65["métrica: consulta_invalida"] --> X65
    F1 -- "no: ConfigError" --> M78["métrica: config_error /<br/>credenciales_invalidas"] --> X78
    F3 -- "sí: CredencialesInvalidasError" --> M78
    F3 -- "no: ServicioNoDisponibleError" --> M69["métrica: servicio_no_disponible<br/>(con las calls hechas)"] --> X69
    F2 -- "sí: ContratoInvalidoError" --> M76["métrica: contrato_invalido<br/>(con las calls hechas)"] --> X76

    %% ================================================================ ESTILOS
    classDef cli fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d
    classDef pipe fill:#dcfce7,stroke:#15803d,color:#0b3d1f
    classDef llm fill:#fef9c3,stroke:#a16207,color:#422006
    classDef sec fill:#fee2e2,stroke:#b91c1c,color:#450a0a
    classDef met fill:#f3e8ff,stroke:#7e22ce,color:#3b0764
    classDef exit fill:#e5e7eb,stroke:#111827,color:#111827
    class A0,A1,A1E,A2,A3,A4,A5,A6,A7,A8 cli
    class P1,P1E,P2,P3,R1,R2,R3,R4,R5,R6,O1,O3,O4 pipe
    class L0,L1,L1S,L2,L3,L4,L4A,L4B,L5,L6,L7,L8,L9,F1,F2,F3 llm
    class G1,G1D,G2,O2,SAFE sec
    class M1,M2,M65,M69,M76,M78 met
    class X0,X65,X69,X76,X78 exit
```

---

## 2. Las compuertas de seguridad por dentro

```mermaid
flowchart TD
    %% ================================================================ ENTRADA
    subgraph IN["check_input(ticket) — src/guardrails/guard.py"]
        direction TB
        I0["normalize: NFKC + sin invisibles<br/>(la misma idea que el sanitizador del prompt)"]
        I1["EN PARALELO, cada clasificador distinto una sola vez<br/>(el juez se comparte entre checks)"]
        subgraph IC["checks.input del YAML"]
            direction LR
            C1["regex · fold() = copia sin tildes<br/>del MISMO largo<br/>frase_de_control · delimitador<br/>suplantacion_de_rol"]
            C2["juez · policy: entrada<br/>clients: gemini → anthropic → safeguard<br/>prompt_injection · jailbreak<br/>pii_exfiltration · contenido_danino"]
            C3["Prompt Guard 86m (Groq)<br/>puntaje como texto<br/>sin system · máx. 512 tokens"]
            C4["OpenAI Moderation<br/>máximo de ~13 categorías<br/>→ contenido_danino"]
        end
        I2{"algún clasificador<br/>falló?"}
        I3["fallar cerrado:<br/>clasificador_no_disponible → flag<br/>(en failover, solo si fallan todos)"]
        I4["umbrales por código (thresholds del YAML)<br/>gana la decisión MÁS SEVERA"]
        I5["d.text = reemplazo de frases de control<br/>por control-bloqueado (si la regex está activa)<br/>+ mask_pii: mail, teléfono, tarjeta con Luhn"]
        I6(["Decision: action · text · reasons · scores<br/>usage (tokens) · policy_version · latency_s"])
        I0 --> I1 --> IC --> I2
        I2 -- sí --> I3 --> I4
        I2 -- no --> I4
        I4 --> I5 --> I6
    end

    %% ================================================================ UMBRALES ENTRADA
    subgraph TIN["Decisiones de entrada"]
        direction TB
        T1["block ≥ 0,9: prompt_injection · jailbreak · pii_exfiltration"]
        T2["solo flag: frase_de_control · delimitador · suplantacion_de_rol<br/>prompt_guard · contenido_danino (no ataca al modelo)"]
        T3["informativo: pii (enmascarada)"]
    end
    I4 -.- TIN

    %% ================================================================ SALIDA
    subgraph OUTG["check_output(answer, protected) — si output_gate: true"]
        direction TB
        K0["normalize"]
        subgraph FIX["pasos fijos (siempre que haya guardrails)"]
            direction TB
            K1["mask_pii · tarjeta válida → tarjeta_en_respuesta (block)"]
            K2["find_leaks: canary o títulos del system → canary_leak (block)"]
            K3["regex de salida: eco_frase_de_control (block)<br/>promesa_de_plazo (flag, calidad)"]
        end
        subgraph OC["checks.output del YAML (en paralelo)"]
            direction LR
            K4["OpenAI Moderation<br/>→ respuesta_danina"]
            K5["juez · policy: salida · recibe SOLO el answer<br/>respuesta_danina · filtracion_prompt · fuera_de_rol"]
        end
        K6["umbrales → la más severa gana<br/>respuesta_danina ≥ 0,5 block<br/>filtracion_prompt · fuera_de_rol: flag 0,5 / block 0,9"]
        K7(["Decision · d.text = answer con PII enmascarada"])
        K0 --> FIX --> OC --> K6 --> K7
    end

    %% ================================================================ CONTRATO
    subgraph APPLY["apply_guard — de decisiones a contrato (pipeline)"]
        direction TB
        Z1{"salida = block?"}
        Z2["safe_output<br/>descarta TODA la generación:<br/>un modelo manipulado contamina los 4 campos"]
        Z3{"PII en el answer?"}
        Z4["answer = d.text (enmascarado)<br/>el resto no cambia"]
        Z5{"flag en entrada<br/>o en salida?"}
        Z6["escalate_to_human PRIMERA<br/>(se mueve o se agrega · hasta 4 acciones)"]
        Z7(["TriageOutput"])
        Z1 -- sí --> Z2 --> Z7
        Z1 -- no --> Z3
        Z3 -- sí --> Z4 --> Z5
        Z3 -- no --> Z5
        Z5 -- sí --> Z6 --> Z7
        Z5 -- no --> Z7
    end

    I6 -- "block → safe_output sin llamar al modelo<br/>allow/flag → d.text va al prompt" --> PROMPTN["prompt + LLM + Pydantic"]
    PROMPTN --> K0
    K7 --> Z1

    classDef sec fill:#fee2e2,stroke:#b91c1c,color:#450a0a
    classDef cls fill:#ffedd5,stroke:#c2410c,color:#431407
    classDef pipe fill:#dcfce7,stroke:#15803d,color:#0b3d1f
    class I0,I1,I2,I3,I4,I5,I6,K0,K1,K2,K3,K6,K7,T1,T2,T3 sec
    class C1,C2,C3,C4,K4,K5 cls
    class Z1,Z2,Z3,Z4,Z5,Z6,Z7,PROMPTN pipe
```

---

## 3. Secuencia de una consulta normal (con guardrails)

```mermaid
sequenceDiagram
    autonumber
    actor U as Sistema de tickets
    participant CLI as main.py
    participant GI as check_input
    participant J as Juez (Gemini)
    participant PG as Prompt Guard (Groq)
    participant OM as OpenAI Moderation
    participant P as pipeline + prompts
    participant G as Gemini (triage)
    participant GO as check_output
    participant M as metrics.jsonl

    U->>CLI: python -m src.main "Me cobraron dos veces"
    CLI->>CLI: request_id · verifica la sal · build_guardrails
    CLI->>P: run(ticket, version, guard)
    P->>P: validate_ticket (vacío / 2000 caracteres)
    P->>GI: check_input(ticket)
    par clasificadores en paralelo
        GI->>GI: regex (frases, delimitador, rol)
        GI->>J: policy entrada (tool moderate_entrada)
        J-->>GI: 4 puntajes
        GI->>PG: texto (sin system)
        PG-->>GI: "0.0004"
        GI->>OM: moderations.create
        OM-->>GI: ~13 categorías
    end
    GI-->>P: Decision allow · d.text (PII enmascarada)
    P->>P: build_prompt + sanitize_ticket + canary + tool
    P->>G: generate(system, messages, tool forzada)
    G-->>P: argumentos de la tool (JSON)
    P->>P: Pydantic → raw_output (si falla: corrección y reintento)
    P->>GO: check_output(answer, protected=[canary, títulos])
    par pasos fijos y clasificadores
        GO->>GO: PII · canary · eco · promesas
        GO->>OM: moderations.create
        GO->>J: policy salida (solo el answer)
    end
    GO-->>P: Decision allow
    P->>P: apply_guard → TriageOutput
    P-->>CLI: TriageResult (output, calls, decisiones)
    CLI->>M: build_record + append (sin texto)
    CLI-->>U: stdout: JSON · exit 0
```
