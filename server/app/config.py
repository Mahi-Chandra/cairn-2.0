"""Application configuration and startup validation."""

from functools import lru_cache
from typing import Literal, Self
from urllib.parse import urlparse

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

EXPECTED_EMBED_DIM = 512
PLACEHOLDER_SESSION_SECRET = "replace-with-a-random-secret-at-least-32-chars"

KNOWN_EMBED_MODEL_DIMS: dict[str, int] = {
    "voyage-3-lite": 512,
    "voyage-3": 1024,
    "voyage-3-large": 1024,
}


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables and .env files."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        extra="ignore",
        populate_by_name=True,
    )

    ENV: Literal["dev", "prod"] = "dev"
    BASE_URL: str = "http://localhost:8787"
    DATABASE_URL: str = "postgresql+psycopg://cairn:cairn@localhost:5432/cairn"
    SESSION_SECRET: str = Field(min_length=32)
    GOOGLE_CLIENT_ID: str | None = None
    GOOGLE_CLIENT_SECRET: str | None = None
    LLM_PROVIDER: Literal["anthropic", "ollama", "fake"] = "ollama"
    EMBEDDING_PROVIDER: Literal["voyage", "ollama", "fake"] | None = Field(
        default=None,
        validation_alias=AliasChoices("EMBEDDING_PROVIDER", "EMBED_PROVIDER"),
    )
    ANTHROPIC_API_KEY: str | None = None
    ANTHROPIC_BASE_URL: str = "https://api.anthropic.com"
    VOYAGE_API_KEY: str | None = None
    VOYAGE_BASE_URL: str = "https://api.voyageai.com"
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    LLM_TIMEOUT_SECONDS: float = Field(default=120.0, gt=0.0)
    EMBED_MODEL: str = Field(
        default="nomic-embed-text",
        validation_alias=AliasChoices("EMBED_MODEL", "EMBEDDING_MODEL"),
    )
    EMBED_DIM: int = Field(
        default=EXPECTED_EMBED_DIM,
        validation_alias=AliasChoices("EMBED_DIM", "EMBEDDING_DIM"),
    )
    EXTRACT_MODEL: str = Field(
        default="llama3.2",
        validation_alias=AliasChoices("EXTRACT_MODEL", "EXTRACTION_MODEL"),
    )
    EXTRACTION_MAX_OUTPUT_TOKENS: int = Field(default=800, ge=100, le=8192)
    EXTRACTION_DAILY_CAP_PER_KEY: int = Field(default=500, ge=0)
    KEY_PREFIX: str = "ck"
    PRODUCT_NAME: str = "Cairn"
    S1_SIMILARITY_THRESHOLD: float = Field(default=0.80, ge=0.0, le=1.0)
    RAW_INPUT_RETENTION_DAYS: int = Field(default=30, ge=1)
    MCP_ALLOWED_HOSTS: list[str] = []
    MCP_ALLOWED_ORIGINS: list[str] = []
    MAX_REQUEST_BODY_BYTES: int = Field(default=256 * 1024, ge=1)
    RATE_LIMIT_REQUESTS_PER_MINUTE: int = Field(default=60, ge=0)
    IP_RATE_LIMIT_PER_MIN: int = Field(default=30, ge=0)
    TRUSTED_PROXY_CIDRS: list[str] = Field(
        default_factory=lambda: [
            "127.0.0.1/32",
            "::1/128",
            "10.0.0.0/8",
            "172.16.0.0/12",
            "192.168.0.0/16",
            "100.64.0.0/10",
        ]
    )
    MAX_QUARANTINED_PER_KEY: int = Field(default=100, ge=1)
    ENABLE_INGEST_WORKER: bool = True
    INGEST_WORKER_POLL_SECONDS: float = Field(default=1.0, gt=0.0)
    INGEST_HEARTBEAT_SECONDS: float = Field(default=30.0, gt=0.0)
    INGEST_STALE_LOCK_SECONDS: int = Field(default=300, ge=1)
    INGEST_REAPER_INTERVAL_SECONDS: float = Field(default=60.0, gt=0.0)
    INGEST_SHUTDOWN_GRACE_SECONDS: float = Field(default=2.0, gt=0.0)

    @field_validator("DATABASE_URL")
    @classmethod
    def normalize_database_driver(cls, value: str) -> str:
        """Ensure postgres:// or postgresql:// URLs use the installed psycopg v3 driver."""
        if value.startswith("postgres://"):
            return "postgresql+psycopg://" + value[len("postgres://") :]
        if value.startswith("postgresql://"):
            return "postgresql+psycopg://" + value[len("postgresql://") :]
        return value

    @model_validator(mode="after")
    def reject_placeholder_secret_in_prod(self) -> Self:
        """Reject the .env.example placeholder SESSION_SECRET when ENV is prod."""
        if self.ENV == "prod" and self.SESSION_SECRET == PLACEHOLDER_SESSION_SECRET:
            raise ValueError("SESSION_SECRET must not use the .env.example placeholder in prod.")
        return self


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()


def get_effective_embedding_provider(settings: Settings) -> Literal["voyage", "ollama", "fake"]:
    """Resolve the active embedding provider name from explicit setting or LLM_PROVIDER."""
    if settings.EMBEDDING_PROVIDER is not None:
        return settings.EMBEDDING_PROVIDER
    if settings.LLM_PROVIDER == "anthropic":
        return "voyage"
    if settings.LLM_PROVIDER == "ollama":
        return "ollama"
    return "fake"


def get_provider_health_names(settings: Settings) -> dict[str, str]:
    """Return active LLM and embedding provider names only (never keys or prefixes)."""
    return {
        "llm": settings.LLM_PROVIDER,
        "embeddings": get_effective_embedding_provider(settings),
    }


def get_mcp_allowed_hosts_and_origins(settings: Settings) -> tuple[list[str], list[str]]:
    """Derive MCP allowed Host and Origin entries from BASE_URL plus any configured extras."""
    hosts: list[str] = []
    origins: list[str] = []
    parsed = urlparse(settings.BASE_URL.strip())
    if parsed.netloc:
        hosts.append(parsed.netloc)
        if parsed.port is None and parsed.hostname:
            hosts.append(f"{parsed.hostname}:*")
        if parsed.scheme:
            origin = f"{parsed.scheme}://{parsed.netloc}"
            origins.append(origin)
            if parsed.port is None and parsed.hostname:
                origins.append(f"{parsed.scheme}://{parsed.hostname}:*")

    for extra_host in settings.MCP_ALLOWED_HOSTS:
        if extra_host not in hosts:
            hosts.append(extra_host)
    for extra_origin in settings.MCP_ALLOWED_ORIGINS:
        if extra_origin not in origins:
            origins.append(extra_origin)
    return hosts, origins


def validate_startup_settings(settings: Settings) -> None:
    """Validate critical invariants that must hold at server startup."""
    if settings.EMBED_DIM != EXPECTED_EMBED_DIM:
        raise RuntimeError(
            f"EMBED_DIM must be {EXPECTED_EMBED_DIM} to match database vector({EXPECTED_EMBED_DIM}) "
            f"schema; got {settings.EMBED_DIM}."
        )

    embed_provider = get_effective_embedding_provider(settings)
    if settings.LLM_PROVIDER == "anthropic" and not (
        settings.ANTHROPIC_API_KEY and settings.ANTHROPIC_API_KEY.strip()
    ):
        raise RuntimeError("ANTHROPIC_API_KEY must be set when LLM_PROVIDER=anthropic.")

    if embed_provider == "voyage":
        if not (settings.VOYAGE_API_KEY and settings.VOYAGE_API_KEY.strip()):
            raise RuntimeError("VOYAGE_API_KEY must be set when embedding provider is voyage.")
        expected_model_dim = KNOWN_EMBED_MODEL_DIMS.get(settings.EMBED_MODEL)
        if expected_model_dim is not None and settings.EMBED_DIM != expected_model_dim:
            raise RuntimeError(
                f"EMBED_DIM={settings.EMBED_DIM} does not match expected dimension "
                f"{expected_model_dim} for Voyage model {settings.EMBED_MODEL!r}."
            )
