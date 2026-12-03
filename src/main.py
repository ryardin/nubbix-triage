"""CLI del servicio de triage de Nubbix.

Uso (desde la raíz del proyecto, con el venv activo):
    python -m src.main "No puedo entrar a mi cuenta"
    python -m src.main "Me cobraron dos veces" --prompt v2 --provider groq
    type ticket.txt | python -m src.main            (Windows: el ticket por entrada estándar)
    python -m src.main "..." -v                     (más detalle en stderr)

Salida:
    stdout: SOLO el JSON del contrato {answer, confidence, category, actions}, para que otro
            sistema lo pueda consumir sin filtrar nada.
    stderr: avisos y errores (reintentos, failover, el motivo de un error).

Códigos de salida (convención sysexits de Unix, para que quien llama distinga los casos):
    0   OK: el JSON está en stdout.
    65  ConsultaInvalidaError: ticket vacío o demasiado largo. Error de quien llama:
        no tiene sentido reintentar con el mismo texto.
    69  ServicioNoDisponibleError: ningún proveedor respondió. Reintentar más tarde.
    76  ContratoInvalidoError: hubo respuesta, pero ninguna cumplió el contrato.
    78  ConfigError o CredencialesInvalidasError: falta una API key, todas las keys fueron
        rechazadas, versión de prompt inexistente, .env mal armado.
    2   Uso incorrecto de la CLI (lo informa argparse).
    1   Error inesperado (un bug).

Cada ejecución escribe una línea en data/metrics.jsonl (también si falla), con un
request_id que aparece además en cada línea de stderr, para cruzar las dos fuentes.
"""

import argparse
import logging
import sys
import time
import uuid

EXIT_CONFIG = 78          # EX_CONFIG: error de configuración

# config.py valida el entorno AL IMPORTARSE (por ejemplo, LOG_RAW_TEXT=true en producción
# frena el programa). Ese error ocurre antes de main(), así que se atrapa acá para mostrar
# un mensaje claro en lugar de un traceback.
try:
    from src import config, metrics
    from src.guard_setup import build_guardrails
    from src.guardrails import GuardrailsConfigError
    from src.pipeline import (
        DEFAULT_VERSION,
        ConsultaInvalidaError,
        ContratoInvalidoError,
        CredencialesInvalidasError,
        PipelineError,
        ServicioNoDisponibleError,
        run,
    )
    from src.prompts import PROMPTS_DIR
except Exception as import_error:
    if type(import_error).__name__ != "ConfigError":
        raise
    print(f"error: configuración: {import_error}", file=sys.stderr)
    sys.exit(EXIT_CONFIG)

EXIT_OK = 0
EXIT_UNEXPECTED = 1
EXIT_INVALID_INPUT = 65   # EX_DATAERR: los datos de entrada son incorrectos
EXIT_UNAVAILABLE = 69     # EX_UNAVAILABLE: el servicio no está disponible
EXIT_BAD_CONTRACT = 76    # EX_PROTOCOL: el servicio remoto respondió algo inválido

logger = logging.getLogger("src.main")


def resolve_version(name: str) -> str:
    """Acepta el nombre completo ("v2_few_shot") o el corto ("v2")."""
    versions = sorted(path.stem for path in PROMPTS_DIR.glob("v*.yaml"))
    if name in versions:
        return name
    matches = [version for version in versions if version.startswith(name + "_")]
    if len(matches) == 1:
        return matches[0]
    raise config.ConfigError(f"Versión de prompt desconocida: '{name}'. Opciones: {', '.join(versions)}.")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m src.main",
        description="Triage de un ticket de soporte de Nubbix: imprime el JSON "
                    "{answer, confidence, category, actions} por stdout.",
    )
    parser.add_argument("ticket", nargs="?",
                        help="Texto del ticket. Si se omite, se lee de la entrada estándar.")
    parser.add_argument("-p", "--prompt", default=DEFAULT_VERSION,
                        help=f"Versión de prompt: v1, v2, v3 o el nombre completo (por defecto {DEFAULT_VERSION}).")
    parser.add_argument("--provider", choices=list(config.PROVIDERS),
                        help="Usar solo este proveedor, sin failover. "
                             f"Por defecto se prueban en orden: {', '.join(config.PROVIDER_ORDER)}.")
    parser.add_argument("--sin-guardrails", action="store_true",
                        help="Desactiva la moderación de entrada y salida (solo para comparar; "
                             "por defecto están activos).")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="Más detalle en stderr (proveedor usado, reintentos, tiempos).")
    return parser.parse_args(argv)


def read_ticket(args: argparse.Namespace) -> str:
    """El ticket del argumento o, si no hay, de la entrada estándar (útil para textos largos)."""
    if args.ticket is not None:
        return args.ticket
    if sys.stdin.isatty():
        # Sin argumento y sin nada redirigido: en lugar de quedarse esperando, se avisa.
        raise ConsultaInvalidaError("Falta el ticket: pasalo como argumento o por la entrada estándar.")
    return sys.stdin.read()


# Cada error tipado: (status en metrics.jsonl, código de salida, texto para stderr).
# El orden importa: se toma la primera clase que coincide.
ERRORS = [
    (ConsultaInvalidaError, "consulta_invalida", EXIT_INVALID_INPUT, "consulta inválida"),
    (ServicioNoDisponibleError, "servicio_no_disponible", EXIT_UNAVAILABLE, "servicio no disponible"),
    (ContratoInvalidoError, "contrato_invalido", EXIT_BAD_CONTRACT, "contrato inválido"),
    (CredencialesInvalidasError, "credenciales_invalidas", EXIT_CONFIG, "credenciales"),
    (config.ConfigError, "config_error", EXIT_CONFIG, "configuración"),
    (GuardrailsConfigError, "config_error", EXIT_CONFIG, "configuración de guardrails"),
]


class RequestIdFilter(logging.Filter):
    """Agrega el request_id a cada línea de log de esta ejecución (formato %(request_id)s)."""

    def __init__(self, request_id: str) -> None:
        super().__init__()
        self.request_id = request_id

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = self.request_id
        return True


def main(argv: list[str] | None = None) -> int:
    # La consola de Windows no usa UTF-8 por defecto: sin esto, una "ñ" o un emoji en el
    # JSON harían fallar el print. Se fuerza UTF-8 en las tres vías.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")

    args = parse_args(argv)
    start = time.perf_counter()

    # request_id: conecta la línea de metrics.jsonl con los mensajes de stderr de esta
    # ejecución. En stderr va abreviado (8 caracteres); en la métrica, completo.
    request_id = uuid.uuid4().hex
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        stream=sys.stderr,
        format="%(levelname)s [%(request_id).8s] %(message)s",
    )
    for handler in logging.getLogger().handlers:
        handler.addFilter(RequestIdFilter(request_id))

    # Sin sal no hay hash, y sin hash no se puede escribir la métrica: se verifica ANTES
    # de gastar llamadas a los modelos.
    try:
        config.get_hash_salt()
    except config.ConfigError as error:
        print(f"error: configuración: {error}", file=sys.stderr)
        return EXIT_CONFIG

    version = args.prompt
    ticket = ""
    try:
        version = resolve_version(args.prompt)
        ticket = read_ticket(args)
        providers = [args.provider] if args.provider else None
        guard = None if args.sin_guardrails else build_guardrails()
        result = run(ticket, version=version, providers=providers, guard=guard)
    except KeyboardInterrupt:
        print("interrumpido", file=sys.stderr)
        return 130
    except Exception as error:
        for error_class, status, exit_code, label in ERRORS:
            if isinstance(error, error_class):
                print(f"error: {label}: {error} [request_id {request_id[:8]}]", file=sys.stderr)
                metrics.append(metrics.build_record(
                    request_id=request_id, ticket=ticket, version=version, status=status,
                    calls=error.calls if isinstance(error, PipelineError) else [],
                    guard_input=error.guard_input if isinstance(error, PipelineError) else None,
                    latency_s=time.perf_counter() - start,
                ))
                return exit_code
        # Ningún error conocido: es un bug. Se muestra el traceback completo para arreglarlo.
        logger.exception("error inesperado")
        return EXIT_UNEXPECTED

    metrics.append(metrics.build_record(
        request_id=request_id, ticket=ticket, version=version, status="ok",
        result=result, latency_s=time.perf_counter() - start,
    ))
    print(result.output.model_dump_json(indent=2))
    logger.info("proveedor=%s modelo=%s prompt=%s reintentos=%d llamadas=%d seg=%.2f guard=%s/%s",
                result.provider, result.model, version, result.validation_retries,
                len(result.calls), result.latency_s,
                result.guard_input.action if result.guard_input else "-",
                result.guard_output.action if result.guard_output else "-")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
