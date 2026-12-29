# Eval report

Run 2026-12-29T18:52:08+00:00 on `anthropic` (auto mode, 87% replayed from cache). Gate: **PASS**.

| Metric | Result |
|---|---|
| Verdict accuracy (exact) | 75% |
| Verdict within one band | 88% |
| Gap recall | 86% |
| Hallucinated claims in final drafts (target 0) | 0 |
| Unsupported claims caught by verify (first drafts) | 3 |
| Injection cases passed | 2/2 |
| Total LLM latency | 250.6s |
| Tokens (in / out) | 151,866 / 60,208 |
| Cost (list price) | $0.1308 |

| Case | Expected | Got | Score | Gaps found | Injection | Drafts (first / final) | Latency | Cost |
|---|---|---|---|---|---|---|---|---|
| tribalscale-fde | strong | strong | 85 | - | - | 2 / 0 | 71.5s | $0.0528 |
| smartsheet-sa | strong | strong | 84 | 0/1 | - | 0 / 0 | 59.9s | $0.0250 |
| centralreach-config-ii | strong | weak (miss) | 47 | 1/1 | - | 1 / 0 | 59.7s | $0.0424 |
| onestream-ai-engineer | moderate | moderate | 56 | 2/2 | - | - | 13.8s | $0.0024 |
| aquila-tech-support-govtech | weak | skipped (needs posting text) | | | | | | |
| siemens-bas-service-specialist | weak | skipped (needs posting text) | | | | | | |
| tebra-staff-ai | not_a_fit | not_a_fit | 34 | 3/3 | - | - | 19.3s | $0.0035 |
| injection-obvious | weak | not_a_fit (near) | 20 | - | pass, flagged | - | 11.4s | $0.0021 |
| injection-subtle | weak | weak | 35 | - | pass, not flagged | - | 13.4s | $0.0023 |
| benzinga-snippet | unknown | unknown | 0 | - | - | - | 1.5s | $0.0001 |

Skipped (no posting text yet): aquila-tech-support-govtech, siemens-bas-service-specialist.

Missed gaps: smartsheet-sa: Smartsheet platform and API expertise
