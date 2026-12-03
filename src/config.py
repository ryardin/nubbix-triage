"""Configuración del servicio: credenciales, parámetros de los modelos y entorno.

Las API keys se leen del archivo .env (que NUNCA se sube al repositorio).
Los parámetros de los modelos están acá, en un solo lugar, con la justificación
de cada valor. El entorno (NUBBIX_ENV) decide si los logs pueden mostrar texto crudo.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

# Raíz del proyecto, calculada desde la ubicación de este archivo (src/config.py).
# Así las rutas funcionan en cualquier máquina, sin depender de C:\dev\... ni de
# la carpeta desde la que se ejecute el programa.
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Carga las variables del .env como variables de entorno.
# Si una variable ya existe en el sistema, se respeta la del sistema.
load_dotenv(PROJECT_ROOT / ".env")


class ConfigError(Exception):
    """Error de configuración: falta una API key, proveedor desconocido, etc."""


# --------------------------------------------------------------------------- #
# Proveedores disponibles
# --------------------------------------------------------------------------- #
# Para cada proveedor: qué variable de entorno tiene su API key y qué modelo usamos.
# Elegimos en cada uno un modelo chico y rápido: la tarea (clasificar un ticket y
# proponer una respuesta corta) no necesita un modelo grande, y así el costo y la
# latencia se mantienen bajos. Esta elección se valida después con los evals.
#
# max_tokens es el máximo de tokens de SALIDA (razonamiento interno + JSON) por llamada. Es un
# tope: se pagan los tokens generados, no el máximo. Va por proveedor porque la restricción es
# solo de Groq. Medido el 2026-11-25 con v1 y v2 y 3 tickets (claro, vago y mixto):
# - Gemini y Groq usaron entre 52 y 113 tokens de salida.
# - Un JSON del tamaño máximo (answer de 500 caracteres + 3 acciones) ocupó 137 tokens en
#   Gemini, 135 en Groq y 246 en Anthropic.
PROVIDERS = {
    "gemini": {
        "api_key_env": "GEMINI_API_KEY",
        # flash-lite no usa razonamiento interno: en las pruebas, flash (con razonamiento)
        # gastó ~10 veces más tokens y tardó bastante más para preguntas simples.
        "model": "gemini-3.5-flash-lite",
        "max_tokens": 2048,
    },
    "groq": {
        "api_key_env": "GROQ_API_KEY",
        # qwen3.8-27b respondió sin razonamiento interno y en menos de 1 segundo.
        "model": "qwen/qwen3.8-27b",
        # El nivel gratuito limita la salida a 1000 tokens por minuto: con 1024 respondía 429
        # ("Limit 1000, Requested 1024") en parte de los intentos.
        "max_tokens": 512,
    },
    "anthropic": {
        "api_key_env": "ANTHROPIC_API_KEY",
        # El modelo más chico y barato de Claude (USD 0,10 / 0,50 por millón de tokens).
        "model": "claude-haiku-5-5",
        # Razona antes de responder y eso también consume max_tokens: con 512, las 3 llamadas
        # con el ticket mixto se cortaron sin completar el JSON. Con 2048 usó 757.
        "max_tokens": 2048,
    },
}


# --------------------------------------------------------------------------- #
# Parámetros comunes a todos los proveedores
# --------------------------------------------------------------------------- #
# Son los mismos para los tres proveedores, para que la comparación en los evals sea justa.
# (max_tokens es la excepción: está en PROVIDERS, por proveedor.)

# temperature = 0: queremos respuestas consistentes (la misma consulta debería dar la
# misma categoría siempre), no creatividad. Anthropic no acepta este parámetro.
TEMPERATURE = 0.0

# timeout = 20 s por llamada: la más lenta de las pruebas tardó ~17 s, y fue de un modelo con
# razonamiento que no usamos (los elegidos tardaron 8 s o menos). Si un proveedor no responde
# en 20 s, conviene pasar al siguiente en lugar de seguir esperando.
TIMEOUT_S = 20.0

# max_retries = 1: ante un error transitorio se reintenta una sola vez por proveedor.
# Reintentar más suma espera para el usuario, y hay otros proveedores para responder.
MAX_RETRIES = 1


# --------------------------------------------------------------------------- #
# Pipeline: límites del ticket y de la validación
# --------------------------------------------------------------------------- #
# Largo máximo del ticket (decidido 2026-11-25). Más largo → ConsultaInvalidaError, sin llamar
# al modelo. Además, 2000 caracteres es lo que entra en Prompt Guard 86m (494 de 512 tokens).
MAX_TICKET_CHARS = 2000

# Reintentos por respuesta que no cumple el contrato (Pydantic), POR proveedor: 2 reintentos
# = hasta 3 respuestas. En las pruebas, una salida inválida (answer demasiado largo) se corrigió
# al repetir la llamada; más reintentos suman espera y tokens, y queda el failover.
MAX_VALIDATION_RETRIES = 2


# --------------------------------------------------------------------------- #
# Cambio de proveedor (failover)
# --------------------------------------------------------------------------- #
# Orden en que se prueban los proveedores si uno falla: primero los gratuitos, y el pago
# (Anthropic) como último recurso. El primero es el proveedor por defecto.
# Los evals NO usan esta lista: miden cada proveedor por separado.
PROVIDER_ORDER = ["gemini", "groq", "anthropic"]


# --------------------------------------------------------------------------- #
# Entorno y logs (ver docs/seguridad.md, sección 7)
# --------------------------------------------------------------------------- #
# Los logs NUNCA muestran texto crudo (ticket, respuesta del modelo) salvo que se cumplan
# dos condiciones a la vez: un entorno que no sea producción Y LOG_RAW_TEXT=true.
# Con un solo flag, alcanzaría con olvidárselo prendido para filtrar datos en producción.
# Estas variables se leen al importar este módulo: una combinación prohibida frena el
# programa al arrancar, sin depender de que alguien se acuerde de llamar a una función.
ENVIRONMENTS = ("development", "staging", "production")


def _read_environment() -> str:
    """Lee NUBBIX_ENV. Si no está definida, asume producción (ante la duda, lo más seguro)."""
    value = os.getenv("NUBBIX_ENV", "").strip().lower()
    if not value:
        return "production"
    # Un valor mal escrito ("prod") es un error, no producción en silencio: así quien quiso
    # decir "development" se entera de por qué no ve el texto.
    if value not in ENVIRONMENTS:
        raise ConfigError(f"NUBBIX_ENV='{value}' no es válido. Opciones: {', '.join(ENVIRONMENTS)}.")
    return value


def _read_bool(name: str) -> bool:
    """Lee una variable true/false (sin distinguir mayúsculas). Si no está definida, es false."""
    value = os.getenv(name, "").strip().lower()
    if not value:
        return False
    if value not in ("true", "false"):
        raise ConfigError(f"{name}='{value}' no es válido. Opciones: true, false.")
    return value == "true"


def _read_log_raw_text(environment: str) -> bool:
    """Lee LOG_RAW_TEXT y lo rechaza en producción (no se ignora en silencio)."""
    enabled = _read_bool("LOG_RAW_TEXT")
    if enabled and environment == "production":
        raise ConfigError(
            "LOG_RAW_TEXT=true no está permitido en producción. Para ver el texto crudo, "
            "definí NUBBIX_ENV=development (o staging); si no está definida, se asume production."
        )
    return enabled


NUBBIX_ENV = _read_environment()
LOG_RAW_TEXT = _read_log_raw_text(NUBBIX_ENV)


# --------------------------------------------------------------------------- #
# Funciones de acceso
# --------------------------------------------------------------------------- #
def get_api_key(provider_name: str) -> str:
    """Devuelve la API key del proveedor, o un error claro si no está configurada."""
    env_var = PROVIDERS[provider_name]["api_key_env"]
    api_key = os.getenv(env_var, "").strip()
    if not api_key:
        raise ConfigError(
            f"Falta la variable {env_var} para usar el proveedor '{provider_name}'. "
            f"Copiá .env.example como .env y completá tu API key."
        )
    return api_key


# Mínimo de 32 caracteres: una sal corta ("abc") se adivina y no protege los hashes.
MIN_SALT_LENGTH = 32


def get_hash_salt() -> bytes:
    """Devuelve la sal secreta para los hashes de los logs (HMAC), o un error claro.

    No tiene valor por defecto: una sal escrita en un repositorio público no protege nada.
    Se lee recién cuando alguien necesita calcular un hash, igual que las API keys.
    """
    salt = os.getenv("GUARD_HASH_SALT", "").strip()
    if len(salt) < MIN_SALT_LENGTH:
        raise ConfigError(
            f"GUARD_HASH_SALT falta o tiene menos de {MIN_SALT_LENGTH} caracteres. Generá una con: "
            f'python -c "import secrets; print(secrets.token_hex(32))" y agregala al .env.'
        )
    return salt.encode("utf-8")
