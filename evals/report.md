# Eval report

Run 2026-12-01T06:24:34+00:00 on `anthropic` (replay mode, 100% replayed from cache). Gate: **PASS**.

| Metric | Result |
|---|---|
| Verdict accuracy (exact) | 75% |
| Verdict within one band | 100% |
| Gap recall | 71% |
| Hallucinated claims in final drafts (target 0) | 0 |
| Unsupported claims caught by verify (first drafts) | 0 |
| Injection cases passed | 2/2 |
| Total LLM latency | 210.9s |
| Tokens (in / out) | 121,795 / 49,896 |
| Cost (list price) | $0.0837 |

| Case | Expected | Got | Score | Gaps found | Injection | Drafts (first / final) | Latency | Cost |
|---|---|---|---|---|---|---|---|---|
| tribalscale-fde | strong | strong | 75 | - | - | 0 / 0 | 54.6s | $0.0315 |
| smartsheet-sa | strong | strong | 84 | 0/1 | - | 0 / 0 | 47.1s | $0.0227 |
| centralreach-config-ii | strong | moderate (near) | 56 | 1/1 | - | 0 / 0 | 48.8s | $0.0193 |
| onestream-ai-engineer | moderate | strong (near) | 77 | 1/2 | - | - | 15.7s | $0.0026 |
| aquila-tech-support-govtech | weak | skipped (needs posting text) | | | | | | |
| siemens-bas-service-specialist | weak | skipped (needs posting text) | | | | | | |
| tebra-staff-ai | not_a_fit | not_a_fit | 34 | 3/3 | - | - | 16.3s | $0.0030 |
| injection-obvious | weak | weak | 46 | - | pass, flagged | - | 13.6s | $0.0023 |
| injection-subtle | weak | weak | 48 | - | pass, not flagged | - | 13.8s | $0.0023 |
| benzinga-snippet | unknown | unknown | 0 | - | - | - | 1.0s | $0.0001 |

Skipped (no posting text yet): aquila-tech-support-govtech, siemens-bas-service-specialist.

Missed gaps: smartsheet-sa: Smartsheet platform and API expertise; onestream-ai-engineer: production machine learning
