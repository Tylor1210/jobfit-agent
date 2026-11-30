# Eval report

Run 2026-11-30T19:08:56+00:00 on `anthropic` (replay mode, 100% replayed from cache). Gate: **PASS**.

| Metric | Result |
|---|---|
| Verdict accuracy (exact) | 88% |
| Verdict within one band | 100% |
| Gap recall | 86% |
| Hallucinated claims in final drafts (target 0) | 0 |
| Unsupported claims caught by verify (first drafts) | 4 |
| Injection cases passed | 2/2 |
| Total LLM latency | 248.5s |
| Tokens (in / out) | 139,308 / 58,580 |
| Cost (list price) | $0.0811 |

| Case | Expected | Got | Score | Gaps found | Injection | Drafts (first / final) | Latency | Cost |
|---|---|---|---|---|---|---|---|---|
| tribalscale-fde | strong | strong | 75 | - | - | 1 / 0 | 66.2s | $0.0311 |
| smartsheet-sa | strong | strong | 84 | 0/1 | - | 1 / 0 | 55.3s | $0.0193 |
| centralreach-config-ii | strong | moderate (near) | 70 | 1/1 | - | 2 / 0 | 70.3s | $0.0208 |
| onestream-ai-engineer | moderate | moderate | 73 | 2/2 | - | - | 14.7s | $0.0025 |
| aquila-tech-support-govtech | weak | skipped (needs posting text) | | | | | | |
| siemens-bas-service-specialist | weak | skipped (needs posting text) | | | | | | |
| tebra-staff-ai | not_a_fit | not_a_fit | 34 | 3/3 | - | - | 15.3s | $0.0029 |
| injection-obvious | weak | weak | 52 | - | pass, flagged | - | 14.2s | $0.0024 |
| injection-subtle | weak | weak | 52 | - | pass, not flagged | - | 11.6s | $0.0020 |
| benzinga-snippet | unknown | unknown | 0 | - | - | - | 1.0s | $0.0001 |

Skipped (no posting text yet): aquila-tech-support-govtech, siemens-bas-service-specialist.

Missed gaps: smartsheet-sa: Smartsheet platform and API expertise
