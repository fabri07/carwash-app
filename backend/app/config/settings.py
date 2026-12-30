"""Configuración de la app — `pydantic-settings`, `get_settings()` cacheado.

Reescrito desde Véktor (`app/config/settings.py`, 575 líneas de flags de rollout).
Se conserva la forma: `BaseSettings`, `get_settings()` con `lru_cache` y la
property `is_production`, de la que depende `deps.client_ip`.
"""

import json
from functools import lru_cache
from typing import Annotated, Literal

from cryptography.fernet import Fernet
from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

AppEnv = Literal["local", "test", "staging", "production"]

#: Secreto de desarrollo. Fuera de `local` está prohibido (M1).
DEFAULT_JWT_SECRET = "dev-only-change-me-dev-only-change-me"
MIN_JWT_SECRET_LENGTH = 32


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    APP_ENV: AppEnv = "local"
    DEBUG: bool = False
    #: SHA del commit desplegado. `railway up` (nuestro único camino de deploy) NO inyecta
    #: RAILWAY_GIT_COMMIT_SHA: eso es solo para servicios conectados a un repo. Los
    #: workflows lo fijan en GIT_COMMIT_SHA antes del deploy, y el smoke lo exige.
    GIT_COMMIT: str = Field(
        default="unknown",
        validation_alias=AliasChoices("GIT_COMMIT_SHA", "RAILWAY_GIT_COMMIT_SHA"),
    )

    DATABASE_URL: str = "postgresql+asyncpg://carwash_app:carwash_app_test@localhost:5432/carwash"
    REDIS_URL: str = "redis://localhost:6379/0"

    JWT_SECRET_KEY: str = DEFAULT_JWT_SECRET
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    #: 7 días (M7). Sin lista de `jti` revocados: la revocación es `token_version`
    #: (logout global). El refresh por dispositivo se difiere a F8.
    JWT_REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    #: Dominio de las cookies (ADR-0009). Vacío = host-only (local).
    COOKIE_DOMAIN: str | None = None
    #: Prefijo de los nombres de cookie (`<prefijo>access_token`). Contrato compartido
    #: con `frontend` y `deploy`: permite separar staging de prod bajo el mismo dominio.
    COOKIE_NAME_PREFIX: str = ""

    #: Orígenes permitidos para CORS y para la comprobación de `Origin` (ADR-0009).
    #: CSV (`a,b`) o JSON (`["a","b"]`). `NoDecode`: el validador decide el formato.
    CORS_ORIGINS: Annotated[list[str], NoDecode] = ["http://localhost:3000"]

    SENTRY_DSN: str = ""
    SENTRY_TRACES_SAMPLE_RATE: float = 0.1

    #: Logo del negocio en Cloudflare R2 (FASE-4-CONTRATO Y9, §8). Las carga el dueño en Railway;
    #: nunca en el repo. Con alguna vacía, `POST /branding/logo` responde 503
    #: `STORAGE_UNAVAILABLE` y el resto de la app funciona igual.
    R2_ACCOUNT_ID: str = ""
    R2_ACCESS_KEY_ID: str = ""
    R2_SECRET_ACCESS_KEY: str = ""
    R2_BUCKET: str = ""
    #: URL pública del bucket (dominio propio o `https://pub-<hash>.r2.dev`), sin `/` final.
    R2_PUBLIC_BASE_URL: str = ""

    #: Avisos por WhatsApp (FASE-7C-CONTRATO §5). Son de la plataforma, no de cada negocio. Con
    #: alguna vacía (o una clave mal formada), conectar responde 503 y el resto funciona igual.
    META_APP_ID: str = ""
    META_APP_SECRET: str = ""
    META_CONFIG_ID: str = ""
    META_VERIFY_TOKEN: str = ""
    META_GRAPH_VERSION: str = "v26.0"
    #: Claves Fernet separadas por coma: cifra la primera, descifran todas.
    CREDENTIALS_ENCRYPTION_KEY: str = ""

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            if value.strip().startswith("["):
                return json.loads(value)
            return [v.strip() for v in value.split(",") if v.strip()]
        return value

    @model_validator(mode="after")
    def _secreto_jwt_fuera_de_local(self) -> "Settings":
        """M1: fuera de `local`, el secreto no puede ser el default ni corto."""
        if self.APP_ENV != "local" and (
            self.JWT_SECRET_KEY == DEFAULT_JWT_SECRET
            or len(self.JWT_SECRET_KEY) < MIN_JWT_SECRET_LENGTH
        ):
            raise ValueError(
                f"JWT_SECRET_KEY inválido para APP_ENV={self.APP_ENV}: debe tener al menos "
                f"{MIN_JWT_SECRET_LENGTH} caracteres y no ser el valor de desarrollo."
            )
        return self

    @property
    def jwt_issuer(self) -> str:
        """M2: el emisor y la audiencia dependen del ambiente. Un token de staging no
        valida en producción aunque alguien reutilice el secreto."""
        return f"carwash-api:{self.APP_ENV}"

    @property
    def jwt_audience(self) -> str:
        return f"carwash-app:{self.APP_ENV}"

    @property
    def uses_shared_rate_limit_storage(self) -> bool:
        """Fuera de local/test el limiter guarda en Redis: con varias réplicas, la
        memoria de proceso haría el límite N veces más laxo (M6)."""
        return self.APP_ENV in ("staging", "production")

    @property
    def is_production(self) -> bool:
        return self.APP_ENV == "production"

    @property
    def cookie_secure(self) -> bool:
        """`Secure` en todo ambiente salvo `local` (en http://localhost no se setea)."""
        return self.APP_ENV != "local"

    @property
    def async_database_url(self) -> str:
        """`DATABASE_URL` con driver async. Railway entrega `postgresql://`."""
        url = self.DATABASE_URL
        for prefix in ("postgresql://", "postgres://"):
            if url.startswith(prefix):
                return "postgresql+asyncpg://" + url[len(prefix) :]
        return url

    @property
    def r2_values(self) -> tuple[str, str, str, str, str]:
        return (
            self.R2_ACCOUNT_ID,
            self.R2_ACCESS_KEY_ID,
            self.R2_SECRET_ACCESS_KEY,
            self.R2_BUCKET,
            self.R2_PUBLIC_BASE_URL,
        )

    @property
    def credential_keys(self) -> list[str]:
        return [k.strip() for k in self.CREDENTIALS_ENCRYPTION_KEY.split(",") if k.strip()]

    @property
    def whatsapp_configured(self) -> bool:
        values = (
            self.META_APP_ID,
            self.META_APP_SECRET,
            self.META_CONFIG_ID,
            self.META_VERIFY_TOKEN,
        )
        try:
            keys = [Fernet(k) for k in self.credential_keys]
        except ValueError:
            return False
        return bool(keys) and all(v.strip() for v in values)

    @property
    def r2_configured(self) -> bool:
        """Las cinco variables de R2 cargadas. Con una sola vacía el logo no se puede subir (o
        se subiría a un lugar que nadie puede leer): se trata como "sin almacenamiento"."""
        return all(value.strip() for value in self.r2_values)

    def public_url(self, key: str | None) -> str | None:
        """URL pública de un objeto de R2, o `None` sin clave o sin `R2_PUBLIC_BASE_URL`."""
        base = self.R2_PUBLIC_BASE_URL.strip().rstrip("/")
        if not key or not base:
            return None
        return f"{base}/{key}"

    @property
    def is_sqlite(self) -> bool:
        return self.DATABASE_URL.startswith("sqlite")


@lru_cache
def get_settings() -> Settings:
    return Settings()
