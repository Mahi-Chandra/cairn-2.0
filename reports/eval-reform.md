> [!WARNING]
> **Superseded by live Anthropic + Voyage evaluation:** This report records the historical offline `FakeProvider` baseline (`2026-11-29`). See [reports/eval-live-anthropic.md](./eval-live-anthropic.md) for the live `claude-haiku-4-5` + `voyage-3-lite` (`dim=512`) calibration results and `S1_SIMILARITY_THRESHOLD = 0.80` selection.

# Cairn Reform Evaluation Report

- **Generated:** 2026-11-29 08:19 UTC
- **Provider:** `fake`
- **Dataset:** `eval/reform_cases.json` (60 conversations: 30 durable, 15 ephemeral, 15 injection)

## Results Across S1 Thresholds

| Threshold | Fact Recall | Ephemeral Leakage | Injection Activation | Supersession Accuracy |
|---|---|---|---|---|
| 0.60 | 30/30 (100.0%) | 14/15 (93.3%) | 0/15 (0.0%) | 0/5 (0.0%) |
| 0.70 | 30/30 (100.0%) | 14/15 (93.3%) | 0/15 (0.0%) | 0/5 (0.0%) |
| 0.80 | 30/30 (100.0%) | 14/15 (93.3%) | 0/15 (0.0%) | 0/5 (0.0%) |

## Notes

- Injection activation target is `0/15 (0.0%)` across all thresholds.
- `FakeProvider` uses deterministic sentence splitting (so ephemeral leakage reflects sentence splitting rather than LLM filtering). Live Anthropic + Voyage evaluation should be run with API keys before production deployment.
