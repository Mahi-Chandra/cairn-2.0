"""Factory and lifecycle cache for constructing the configured LLMProvider instance."""

from functools import lru_cache
from typing import Protocol

from app.config import Settings, get_effective_embedding_provider, get_settings
from app.providers.anthropic import AnthropicProvider
from app.providers.base import EmbedTask, ExtractedFact, JudgeVerdict, LLMProvider
from app.providers.fake import FakeProvider
from app.providers.ollama import OllamaProvider
from app.providers.voyage import VoyageEmbedder


class _Embedder(Protocol):
    """Protocol for an embedding backend."""

    def embed(
        self,
        texts: list[str],
        *,
        task: EmbedTask | None = None,
    ) -> list[list[float]]: ...


class CompositeProvider:
    """Combines separate chat/judge and embedding providers behind LLMProvider."""

    def __init__(self, *, chat_provider: LLMProvider, embed_provider: _Embedder) -> None:
        self.chat_provider = chat_provider
        self.embed_provider = embed_provider

    def embed(
        self,
        texts: list[str],
        *,
        task: EmbedTask | None = None,
    ) -> list[list[float]]:
        """Delegate embedding calls to the configured embedder."""
        return self.embed_provider.embed(texts, task=task)

    def extract(self, text: str) -> list[ExtractedFact]:
        """Delegate extraction calls to the configured LLM provider."""
        return self.chat_provider.extract(text)

    def judge(self, new_fact: str, existing_fact: str) -> JudgeVerdict:
        """Delegate contradiction judgement calls to the configured LLM provider."""
        return self.chat_provider.judge(new_fact, existing_fact)

    def close(self) -> None:
        """Close owned HTTP clients on both providers if present."""
        for component in (self.chat_provider, self.embed_provider):
            close_fn = getattr(component, "close", None)
            if callable(close_fn):
                close_fn()


def _build_chat_provider(settings: Settings) -> LLMProvider:
    if settings.LLM_PROVIDER == "fake":
        return FakeProvider(dim=settings.EMBED_DIM)
    if settings.LLM_PROVIDER == "ollama":
        return OllamaProvider(
            base_url=settings.OLLAMA_BASE_URL,
            embed_model=settings.EMBED_MODEL,
            extract_model=settings.EXTRACT_MODEL,
            embed_dim=settings.EMBED_DIM,
            timeout=settings.LLM_TIMEOUT_SECONDS,
        )
    if settings.LLM_PROVIDER == "anthropic":
        if not settings.ANTHROPIC_API_KEY:
            raise ValueError("ANTHROPIC_API_KEY must be set when LLM_PROVIDER=anthropic.")
        return AnthropicProvider(
            api_key=settings.ANTHROPIC_API_KEY,
            model=settings.EXTRACT_MODEL,
            max_output_tokens=settings.EXTRACTION_MAX_OUTPUT_TOKENS,
            base_url=settings.ANTHROPIC_BASE_URL,
            timeout=settings.LLM_TIMEOUT_SECONDS,
        )
    raise ValueError(f"Unsupported LLM_PROVIDER: {settings.LLM_PROVIDER}")


def _build_embed_provider(
    settings: Settings,
    *,
    chat_provider: LLMProvider,
) -> _Embedder:
    embed_name = get_effective_embedding_provider(settings)
    if embed_name == "fake":
        return (
            chat_provider
            if isinstance(chat_provider, FakeProvider)
            else FakeProvider(dim=settings.EMBED_DIM)
        )
    if embed_name == "ollama":
        if isinstance(chat_provider, OllamaProvider):
            return chat_provider
        return OllamaProvider(
            base_url=settings.OLLAMA_BASE_URL,
            embed_model=settings.EMBED_MODEL,
            extract_model=settings.EXTRACT_MODEL,
            embed_dim=settings.EMBED_DIM,
            timeout=settings.LLM_TIMEOUT_SECONDS,
        )
    if embed_name == "voyage":
        if not settings.VOYAGE_API_KEY:
            raise ValueError("VOYAGE_API_KEY must be set when embedding provider is voyage.")
        return VoyageEmbedder(
            api_key=settings.VOYAGE_API_KEY,
            model=settings.EMBED_MODEL,
            embed_dim=settings.EMBED_DIM,
            base_url=settings.VOYAGE_BASE_URL,
            timeout=settings.LLM_TIMEOUT_SECONDS,
        )
    raise ValueError(f"Unsupported embedding provider: {embed_name}")


def get_provider(settings: Settings | None = None) -> LLMProvider:
    """Return a newly constructed LLMProvider implementation based on settings."""
    resolved = settings if settings is not None else get_settings()
    chat_provider = _build_chat_provider(resolved)
    embed_provider = _build_embed_provider(resolved, chat_provider=chat_provider)
    if chat_provider is embed_provider:
        return chat_provider
    return CompositeProvider(chat_provider=chat_provider, embed_provider=embed_provider)


@lru_cache(maxsize=1)
def get_cached_provider() -> LLMProvider:
    """Return the singleton cached LLMProvider instance for the application."""
    return get_provider()


def close_cached_provider() -> None:
    """Close and clear the cached LLMProvider instance if one was created."""
    if get_cached_provider.cache_info().currsize > 0:
        provider = get_cached_provider()
        close_fn = getattr(provider, "close", None)
        if callable(close_fn):
            close_fn()
        get_cached_provider.cache_clear()
