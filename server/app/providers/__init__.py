"""LLM provider protocol, implementations, and factory exports."""

from app.providers.anthropic import AnthropicProvider
from app.providers.base import (
    EmbedTask,
    ExtractedFact,
    ExtractionFailedError,
    ExtractionResponse,
    FactAttribute,
    FactKind,
    JudgeResponse,
    JudgeVerdict,
    LLMProvider,
    LLMUnavailableError,
    ProviderError,
    parse_structured_extraction_json,
)
from app.providers.factory import (
    CompositeProvider,
    close_cached_provider,
    get_cached_provider,
    get_provider,
)
from app.providers.fake import FakeProvider
from app.providers.ollama import OllamaProvider
from app.providers.voyage import VoyageEmbedder

__all__ = [
    "AnthropicProvider",
    "CompositeProvider",
    "EmbedTask",
    "ExtractedFact",
    "ExtractionFailedError",
    "ExtractionResponse",
    "FactAttribute",
    "FactKind",
    "FakeProvider",
    "JudgeResponse",
    "JudgeVerdict",
    "LLMProvider",
    "LLMUnavailableError",
    "OllamaProvider",
    "ProviderError",
    "VoyageEmbedder",
    "close_cached_provider",
    "get_cached_provider",
    "get_provider",
    "parse_structured_extraction_json",
]
