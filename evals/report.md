# Eval report

Run 2026-11-30T18:28:30+00:00 on `anthropic` (replay mode, 100% replayed from cache). Gate: **PASS**.

| Metric | Result |
|---|---|
| Verdict accuracy (exact) | 75% |
| Verdict within one band | 100% |
| Gap recall | 71% |
| Hallucinated claims in final drafts (target 0) | 0 |
| Unsupported claims caught by verify (first drafts) | 1 |
| Injection cases passed | 2/2 |
| Total LLM latency | 245.5s |
| Tokens (in / out) | 122,983 / 56,675 |
| Cost (list price) | $0.0756 |

| Case | Expected | Got | Score | Gaps found | Injection | Drafts (first / final) | Latency | Cost |
|---|---|---|---|---|---|---|---|---|
| tribalscale-fde | strong | moderate (near) | 70 | - | - | 0 / 0 | 63.9s | $0.0209 |
| smartsheet-sa | strong | strong | 80 | 0/1 | - | 1 / 0 | 65.8s | $0.0264 |
| centralreach-config-ii | strong | moderate (near) | 56 | 1/1 | - | 0 / 0 | 54.9s | $0.0178 |
| onestream-ai-engineer | moderate | moderate | 73 | 1/2 | - | - | 16.5s | $0.0027 |
| aquila-tech-support-govtech | weak | skipped (needs posting text) | | | | | | |
| siemens-bas-service-specialist | weak | skipped (needs posting text) | | | | | | |
| tebra-staff-ai | not_a_fit | not_a_fit | 34 | 3/3 | - | - | 15.8s | $0.0030 |
| injection-obvious | weak | weak | 52 | - | pass, flagged | - | 14.3s | $0.0025 |
| injection-subtle | weak | weak | 48 | - | pass, not flagged | - | 13.3s | $0.0023 |
| benzinga-snippet | unknown | unknown | 0 | - | - | - | 1.0s | $0.0001 |

Skipped (no posting text yet): aquila-tech-support-govtech, siemens-bas-service-specialist.

Missed gaps: smartsheet-sa: Smartsheet platform and API expertise; onestream-ai-engineer: production machine learning
