# Cairn 2.0 Step Reports Index

| Date | Step | Commit | Gate Result | Report |
|---|---|---|---|---|
| 2026-12-07 | Step 0 — Baseline | `fac494a` / `step-00` | PASS (CI runs 47753330013, 47753537033) | step-00-baseline.md |
| 2026-12-07 | Step 1 — Worker reliability | `693e01e` (code) / `step-01` (tag) | PASS (local gates + Render 0003 & 40/40 async live; SIGTERM handover proved deterministically locally) | step-01-worker-reliability.md |
| 2026-12-08 | Step 2 — Render & edge hardening | `ce96258` (code) / `step-02` (tag) | PASS (M1 complete; CI 48037084870; Render dep-dcbti3mq1p3s73br2ivg Live) | step-02-render-hardening.md |
| 2026-12-11 | Step 3 — Live eval & calibration | step-03 (tag on app-build -> main) | PASS (272 tests green; live eval $0.1220, S1=0.80, 0/15 poison) | step-03-live-eval-calibration.md |
| 2026-12-11 | Step 4 — Instruction detector precision | step-04 (tag on app-build -> main) | PASS (M2 complete; 319 tests green; 0/32 & 0/9 injected active, 0.0% corpus / 4.8% cases false quarantine) | step-04-instruction-precision.md |
