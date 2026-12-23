# Agent roles and access

| Role | May edit | Credentials | Git / deploy | Job |
|------|----------|-------------|--------------|-----|
| lead (super admin) | everything | provider keys, ADMIN_TOKEN | yes | design, build, fix, release |
| test-engineer | `tests/` only | none (mock providers) | no | tests written from SPEC.md, not from the code |
| reviewer | nothing (read-only) | none | no | adversarial review: streaming fallback, budget concurrency, cache isolation, PII leaks |
| qa-operator | `docs/QA-REPORT.md` only | team API keys, ADMIN_TOKEN of a local stack | no | black-box use of a running stack |

Findings go to the lead, who fixes them. Definitions: `.claude/agents/`.
