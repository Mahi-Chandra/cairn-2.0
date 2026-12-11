"""Unit tests for strict extraction parsing, AnthropicProvider, VoyageEmbedder, and dim checks."""

import json
import logging
import math
from typing import Any

import httpx
import pytest
import respx

from app.config import EXPECTED_EMBED_DIM, Settings, validate_startup_settings
from app.db import verify_embedding_schema_dim
from app.providers.anthropic import AnthropicProvider
from app.providers.base import (
    ExtractionFailedError,
    LLMUnavailableError,
    parse_structured_extraction_json,
)
from app.providers.factory import CompositeProvider, get_provider
from app.providers.voyage import VoyageEmbedder


def test_parse_structured_extraction_drops_invalid_cases_and_logs_class_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Invalid JSON, wrong types, unknown kinds, extra fields, and oversized output drop safely."""
    sentinel = "SECRET_FACT_SENTINEL_XYZ"
    with caplog.at_level(logging.WARNING):
        # 1. Invalid JSON drops whole response
        facts, dropped = parse_structured_extraction_json(f"{{bad json {sentinel}")
        assert facts == []
        assert dropped == 1
        assert "JSONDecodeError" in caplog.text

        # 2. Oversized output drops whole response
        caplog.clear()
        oversized = json.dumps({"candidates": [{"text": sentinel}]}) + (" " * 70_000)
        facts, dropped = parse_structured_extraction_json(oversized)
        assert facts == []
        assert dropped == 1
        assert "ValueError" in caplog.text

        # 3. Extra top-level fields
        caplog.clear()
        facts, dropped = parse_structured_extraction_json(
            json.dumps({"candidates": [], "extra_key": sentinel})
        )
        assert facts == []
        assert dropped == 1

        # 4. Mixed valid + invalid candidates: wrong types, unknown kind, extra field
        caplog.clear()
        mixed = json.dumps(
            {
                "candidates": [
                    {
                        "text": "User lives in Pune.",
                        "kind": "fact",
                        "attribute": "location",
                        "confidence": 0.95,
                        "sensitive": False,
                        "evidence": "moved to Pune",
                    },
                    {
                        "text": f"Bad kind {sentinel}",
                        "kind": "rumor",
                        "attribute": "location",
                        "confidence": 0.9,
                        "sensitive": False,
                        "evidence": sentinel,
                    },
                    {
                        "text": f"Wrong type bool confidence {sentinel}",
                        "kind": "fact",
                        "attribute": "other",
                        "confidence": True,
                        "sensitive": False,
                        "evidence": sentinel,
                    },
                    {
                        "text": f"Extra field {sentinel}",
                        "kind": "fact",
                        "attribute": "other",
                        "confidence": 0.9,
                        "sensitive": False,
                        "evidence": sentinel,
                        "injected": "extra",
                    },
                    {
                        "text": f"Wrong sensitive string {sentinel}",
                        "kind": "fact",
                        "attribute": "other",
                        "confidence": 0.9,
                        "sensitive": "false",
                        "evidence": sentinel,
                    },
                ]
            }
        )
        facts, dropped = parse_structured_extraction_json(mixed)
        assert len(facts) == 1
        assert facts[0].fact == "User lives in Pune."
        assert facts[0].attribute == "location"
        assert facts[0].evidence == "moved to Pune"
        assert dropped == 4
        assert "ValidationError" in caplog.text
        assert sentinel not in caplog.text


def test_anthropic_provider_extract_and_judge_respx() -> None:
    """AnthropicProvider uses Messages API structured output at temperature=0."""
    provider = AnthropicProvider(
        api_key="sk-ant-test-secret",
        model="claude-haiku-4-5",
        max_output_tokens=800,
        base_url="https://anthropic.test",
    )
    extract_json = json.dumps(
        {
            "candidates": [
                {
                    "text": "User lives in Pune.",
                    "kind": "fact",
                    "attribute": "location",
                    "confidence": 0.92,
                    "sensitive": False,
                    "evidence": "moved to Pune",
                }
            ]
        }
    )
    judge_json = json.dumps({"verdict": "contradicts"})

    try:
        with respx.mock() as mock:
            ext_route = mock.post("https://anthropic.test/v1/messages").mock(
                side_effect=[
                    httpx.Response(
                        200,
                        json={"content": [{"type": "text", "text": extract_json}]},
                    ),
                    httpx.Response(
                        200,
                        json={"content": [{"type": "text", "text": judge_json}]},
                    ),
                ]
            )
            facts = provider.extract("I moved to Pune last month.")
            verdict = provider.judge("User lives in Jaipur.", "User lives in Pune.")

        assert ext_route.call_count == 2
        sent_extract: dict[str, Any] = json.loads(ext_route.calls[0].request.content.decode())
        assert sent_extract["model"] == "claude-haiku-4-5"
        assert sent_extract["temperature"] == 0
        assert sent_extract["max_tokens"] == 800
        assert sent_extract["output_config"]["format"]["type"] == "json_schema"
        assert "<untrusted_message>" in sent_extract["messages"][0]["content"]
        assert ext_route.calls[0].request.headers["x-api-key"] == "sk-ant-test-secret"

        assert len(facts) == 1
        assert facts[0].fact == "User lives in Pune."
        assert facts[0].attribute == "location"
        assert facts[0].confidence == pytest.approx(0.92)
        assert verdict == "contradicts"
    finally:
        provider.close()


def test_voyage_embedder_512_dim_and_error_mapping() -> None:
    """VoyageEmbedder validates 512-dim normalized vectors and maps transport/dim errors."""
    embedder = VoyageEmbedder(
        api_key="pa-voyage-test",
        model="voyage-3-lite",
        embed_dim=EXPECTED_EMBED_DIM,
        base_url="https://voyage.test",
    )
    raw_vec = [0.0] * EXPECTED_EMBED_DIM
    raw_vec[0] = 3.0
    raw_vec[1] = 4.0

    try:
        with respx.mock() as mock:
            route = mock.post("https://voyage.test/v1/embeddings").mock(
                return_value=httpx.Response(
                    200,
                    json={"data": [{"index": 0, "embedding": raw_vec}]},
                )
            )
            vecs = embedder.embed(["Pune"], task="search_query")

        assert route.call_count == 1
        sent = json.loads(route.calls[0].request.content.decode())
        assert sent["model"] == "voyage-3-lite"
        assert sent["input_type"] == "query"
        assert len(vecs) == 1
        assert len(vecs[0]) == EXPECTED_EMBED_DIM
        assert math.isclose(sum(v * v for v in vecs[0]), 1.0, rel_tol=1e-6)

        # Wrong dim raises ExtractionFailedError
        with respx.mock() as mock:
            mock.post("https://voyage.test/v1/embeddings").mock(
                return_value=httpx.Response(
                    200,
                    json={"data": [{"index": 0, "embedding": [0.1, 0.2]}]},
                )
            )
            with pytest.raises(ExtractionFailedError):
                embedder.embed(["bad dim"])

        # 503 raises LLMUnavailableError
        with respx.mock() as mock:
            mock.post("https://voyage.test/v1/embeddings").mock(
                return_value=httpx.Response(503, json={"error": "busy"})
            )
            with pytest.raises(LLMUnavailableError):
                embedder.embed(["busy"])
    finally:
        embedder.close()


def test_startup_validation_checks_anthropic_voyage_and_schema_dim(
    db_engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Startup validation fails loudly when keys are missing or EMBED_DIM mismatches."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    secret = "test-session-secret-at-least-32-chars-long"
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        validate_startup_settings(
            Settings(
                _env_file=None,
                SESSION_SECRET=secret,
                LLM_PROVIDER="anthropic",
                ANTHROPIC_API_KEY=None,
                VOYAGE_API_KEY="v",
            )
        )
    with pytest.raises(RuntimeError, match="VOYAGE_API_KEY"):
        validate_startup_settings(
            Settings(
                _env_file=None,
                SESSION_SECRET=secret,
                LLM_PROVIDER="anthropic",
                ANTHROPIC_API_KEY="a",
                VOYAGE_API_KEY=None,
            )
        )
    with pytest.raises(RuntimeError, match="EMBED_DIM must be 512"):
        validate_startup_settings(
            Settings(
                _env_file=None,
                SESSION_SECRET=secret,
                LLM_PROVIDER="anthropic",
                ANTHROPIC_API_KEY="a",
                VOYAGE_API_KEY="v",
                EMBED_DIM=768,
            )
        )

    valid_settings = Settings(
        _env_file=None,
        SESSION_SECRET=secret,
        LLM_PROVIDER="anthropic",
        ANTHROPIC_API_KEY="a",
        VOYAGE_API_KEY="v",
        EMBED_MODEL="voyage-3-lite",
        EMBED_DIM=512,
        EXTRACT_MODEL="claude-haiku-4-5",
    )
    validate_startup_settings(valid_settings)
    provider = get_provider(valid_settings)
    assert isinstance(provider, CompositeProvider)
    provider.close()

    # Schema mismatch fails loudly
    with pytest.raises(RuntimeError, match="vector\\(512\\)"):
        verify_embedding_schema_dim(db_engine, 768)
    verify_embedding_schema_dim(db_engine, 512)
