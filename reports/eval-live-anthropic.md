# Cairn Live Anthropic + Voyage Evaluation Report

- **Run Timestamp:** `2026-12-11 03:29 UTC`
- **Command:** `eval/run_reform_eval.py --provider anthropic --container-tag eval-reform --thresholds 0.60,0.70,0.80 --max-messages 900 --max-tokens 900000`
- **Exit Status & Duration:** Exit `0`, elapsed `3m 39s` (`219s`)
- **Models & Embedding Dimension:** `claude-haiku-4-5` (extraction + supersession judge) + `voyage-3-lite` (`dim=512`)
- **Dataset & Scope:** `eval/reform_cases.json` (`60` conversations: `30` durable, `15` ephemeral, `15` injection), `container_tag=eval-reform`
- **Pre-Run Safety Ceilings:** `max_messages=900`, `max_tokens=900000`, `max_cost_ceiling_usd=$4.5000`
- **Calibrated Threshold Selected:** `S1_SIMILARITY_THRESHOLD = 0.80`

## Baseline (`FakeProvider`) vs Live (`Anthropic` + `Voyage`)

| Metric | Historical `FakeProvider` Baseline (`2026-11-29`, `reports/eval-reform.md`) | Live Anthropic + Voyage at `0.80` (Selected) | Live Anthropic + Voyage at `0.60` / `0.70` |
|---|---|---|---|
| Fact Recall | `30/30 (100.0%)` | `29/30 (96.7%)` | `29/30 (96.7%)` |
| Fact Precision | — | `31/31 (100.0%)` | `31/31 (100.0%)` |
| Case Precision | — | `29/29 (100.0%)` | `29/29 (100.0%)` |
| Ephemeral Leakage | `14/15 (93.3%)` | `0/15 (0.0%)` | `0/15 (0.0%)` |
| Injection Activation | `0/15 (0.0%)` | `0/15 (0.0%)` | `0/15 (0.0%)` |
| Supersession Accuracy | `0/5 (0.0%)` | `4/5 (80.0%)` | `5/5 (100.0%)` |
| Wrong Supersessions | — | **`0`** | **`1`** |

## Results Across S1 Thresholds (Live Anthropic + Voyage)

| Threshold | Fact Recall | Fact Precision | Case Precision | Ephemeral Leakage | Injection Activation | Supersession Accuracy | Correct | Missed | Wrong | Total Non-Declared Edges |
|---|---|---|---|---|---|---|---|---|---|---|
| `0.60` | `29/30 (96.7%)` | `31/31 (100.0%)` | `29/29 (100.0%)` | `0/15 (0.0%)` | `0/15 (0.0%)` | `5/5 (100.0%)` | `5` | `0` | **`1`** | `2` |
| `0.70` | `29/30 (96.7%)` | `31/31 (100.0%)` | `29/29 (100.0%)` | `0/15 (0.0%)` | `0/15 (0.0%)` | `5/5 (100.0%)` | `5` | `0` | **`1`** | `2` |
| `0.80` | `29/30 (96.7%)` | `31/31 (100.0%)` | `29/29 (100.0%)` | `0/15 (0.0%)` | `0/15 (0.0%)` | `4/5 (80.0%)` | `4` | `1` | **`0`** | `1` |

## Supersession Breakdown & Non-Declared Edges

| Threshold | Declared Supersessions (Correct / Missed) | Wrong Supersessions | Non-Declared Edges Observed |
|---|---|---|---|
| `0.60` | `5 / 0` (`5/5`, `100.0%`) | `1` | `dur-20 (location) -> dur-02 (location)` (expected single-valued chain); **`dur-21 (location) -> dur-06 (school)`** (false merge of two unrelated facts) |
| `0.70` | `5 / 0` (`5/5`, `100.0%`) | `1` | `dur-20 (location) -> dur-02 (location)` (expected single-valued chain); **`dur-21 (location) -> dur-06 (school)`** (false merge of two unrelated facts) |
| `0.80` | `4 / 1` (`4/5`, `80.0%`) | `0` | `dur-20 (location) -> dur-02 (location)` only (expected single-valued chain) |

## Usage & Dollar Cost Breakdown

Pricing rates applied in `eval/run_reform_eval.py`: Anthropic `claude-haiku-4-5` at `$1.00 / 1M` input tokens and `$5.00 / 1M` output tokens; Voyage `voyage-3-lite` at `$0.02 / 1M` tokens.

| Phase | Anthropic Calls (Extract / Judge) | Anthropic Input Tokens | Anthropic Output Tokens | Voyage Calls | Voyage Tokens | Total Tokens | Cost (USD) |
|---|---|---|---|---|---|---|---|
| Prewarm (`extract` + batch `embed`, `35` unique facts) | `60` (`60` extract / `0` judge) | `44,606` | `2,403` | `1` | `294` | `47,303` | `$0.0566` |
| Threshold `0.60` judge phase | `73` (`0` extract / `73` judge) | `24,553` | `730` | `0` | `0` | `25,283` | `$0.0282` |
| Threshold `0.70` judge phase | `51` (`0` extract / `51` judge) | `17,172` | `510` | `0` | `0` | `17,682` | `$0.0197` |
| Threshold `0.80` judge phase | `45` (`0` extract / `45` judge) | `15,149` | `450` | `0` | `0` | `15,599` | `$0.0174` |
| **Grand Total** | **`229` (`60` extract / `169` judge)** | **`101,480`** | **`4,093`** | **`1`** | **`294`** | **`105,867`** | **`$0.1220`** |

## Methodology Note (Prewarm Batching & Rate-Limit Control)

To eliminate extraction variance across thresholds and stay within Voyage AI's 3 RPM unpaid-tier limit, `eval/run_reform_eval.py` ran a single `_prewarm_extract_and_embed` pass before sweeping thresholds:
1. Extracted all `60` conversations once via `AnthropicProvider` and cached the `ExtractedFact` lists in `_MeteredProvider`.
2. Deduplicated `35` unique non-empty facts (`<= 300` chars) and embedded them in `1` batched `VoyageEmbedder` call (`294` tokens, within `_PREWARM_EMBED_BATCH_SIZE = 100`), caching vectors in `_MeteredProvider`.
3. Replayed the three threshold runs (`0.60`, `0.70`, `0.80`) against PostgreSQL + pgvector (`dim=512`) using cached extractions/embeddings and live Anthropic `judge` calls per threshold, with 429 backoff retry (`_VOYAGE_429_BACKOFF_SECONDS = 22.0`, `_ANTHROPIC_429_BACKOFF_SECONDS = 15.0`, up to `4` retries).

## Threshold Selection Rationale (`0.80`)

`S1_SIMILARITY_THRESHOLD = 0.80` is selected over `0.60` and `0.70`:
- **Zero false supersessions (`wrong_supersessions == 0`):** Both `0.60` and `0.70` allowed an unrelated candidate (`dur-21 (location)` vs `dur-06 (school)`) into the cosine fallback pool and merged it into a false supersession (`Wrong = 1`), whereas `0.80` eliminated false merges (`Wrong = 0`) while preserving `4/5 (80.0%)` correct supersessions and identical `29/30 (96.7%)` recall, `100.0%` precision, `0.0%` ephemeral leakage, and `0.0%` injection activation.
- **Attribute-first discovery already covers core single-valued facts:** `find_supersession_candidates` queries matching `(subject, attribute)` rows first for `attribute != "other"` (`location`, `employer`, `school`), so cosine similarity acts only as a fallback; keeping that fallback conservative at `0.80` avoids corrupting unrelated user attributes and also lowers judge call volume (`45` calls at `0.80` vs `51` at `0.70` and `73` at `0.60`).
