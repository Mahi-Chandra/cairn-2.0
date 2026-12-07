"""Voyage AI HTTP embeddings provider."""

import logging
import math
from typing import Any

import httpx

from app.providers.base import EmbedTask, ExtractionFailedError, LLMUnavailableError

logger = logging.getLogger(__name__)

_UNAVAILABLE_STATUS_CODES: frozenset[int] = frozenset({429, 502, 503, 504})


def _map_input_type(task: EmbedTask | None) -> str | None:
    """Map Cairn EmbedTask values to Voyage AI input_type values."""
    if task == "search_document":
        return "document"
    if task == "search_query":
        return "query"
    return None


class VoyageEmbedder:
    """Embeddings client backed by POST https://api.voyageai.com/v1/embeddings."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        embed_dim: int,
        base_url: str = "https://api.voyageai.com",
        timeout: float = 120.0,
        client: httpx.Client | None = None,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("Voyage api_key must not be empty.")
        if embed_dim <= 0:
            raise ValueError("embed_dim must be positive.")
        self._api_key = api_key
        self.model = model
        self.embed_dim = embed_dim
        self.base_url = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = (
            client if client is not None else httpx.Client(base_url=self.base_url, timeout=timeout)
        )

    def close(self) -> None:
        """Close the owned HTTP client."""
        if self._owns_client:
            self._client.close()

    def embed(
        self,
        texts: list[str],
        *,
        task: EmbedTask | None = None,
    ) -> list[list[float]]:
        """Generate L2-normalized embeddings via Voyage AI /v1/embeddings."""
        if not texts:
            return []

        endpoint = "/v1/embeddings"
        url = f"{self.base_url}{endpoint}"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "input": texts,
            "model": self.model,
            "truncation": True,
        }
        input_type = _map_input_type(task)
        if input_type is not None:
            payload["input_type"] = input_type

        try:
            response = self._client.post(url, headers=headers, json=payload)
        except (httpx.TimeoutException, httpx.ConnectError, httpx.TransportError) as exc:
            logger.warning("Voyage %s unavailable (%s)", endpoint, type(exc).__name__)
            raise LLMUnavailableError("Voyage embedding provider is unavailable.") from None

        if response.status_code in _UNAVAILABLE_STATUS_CODES:
            logger.warning("Voyage %s unavailable (status=%d)", endpoint, response.status_code)
            raise LLMUnavailableError(
                f"Voyage embedding provider is unavailable (HTTP {response.status_code})."
            ) from None

        if not response.is_success:
            logger.warning("Voyage %s failed (status=%d)", endpoint, response.status_code)
            raise ExtractionFailedError(
                f"Voyage embed request failed with HTTP status {response.status_code}."
            ) from None

        try:
            raw_json: object = response.json()
        except ValueError as exc:
            logger.warning("Voyage %s invalid JSON (%s)", endpoint, type(exc).__name__)
            raise ExtractionFailedError("Voyage embed response was not valid JSON.") from None

        return self._parse_embeddings(raw_json, expected_count=len(texts))

    def _parse_embeddings(self, payload: object, *, expected_count: int) -> list[list[float]]:
        """Validate Voyage embeddings response shape, finite floats, and exact embed_dim."""
        if not isinstance(payload, dict):
            raise ExtractionFailedError("Voyage embed payload must be a JSON object.")
        raw_data = payload.get("data")
        if not isinstance(raw_data, list) or len(raw_data) != expected_count:
            raise ExtractionFailedError("Voyage embed response count did not match input count.")

        indexed_items: list[tuple[int, list[float]]] = []
        for pos, item in enumerate(raw_data):
            if not isinstance(item, dict):
                raise ExtractionFailedError("Voyage embed item must be a JSON object.")
            raw_index = item.get("index", pos)
            if isinstance(raw_index, bool) or not isinstance(raw_index, int):
                raise ExtractionFailedError("Voyage embed item index must be an integer.")
            raw_vec = item.get("embedding")
            if not isinstance(raw_vec, list) or len(raw_vec) != self.embed_dim:
                raise ExtractionFailedError("Voyage embedding vector dimension mismatch.")

            vec: list[float] = []
            for value in raw_vec:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ExtractionFailedError("Voyage embedding contained non-numeric value.")
                fval = float(value)
                if not math.isfinite(fval):
                    raise ExtractionFailedError("Voyage embedding contained non-finite value.")
                vec.append(fval)

            norm = math.sqrt(sum(v * v for v in vec))
            if norm == 0.0:
                raise ExtractionFailedError("Voyage embedding contained zero-norm vector.")
            normalized = [v / norm for v in vec]
            indexed_items.append((raw_index, normalized))

        indexed_items.sort(key=lambda entry: entry[0])
        return [vec for _, vec in indexed_items]
