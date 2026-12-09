# 0004. Proof-Based Adversarial Council

**Tags:** review, verification, advisor, routing
**Links:** GLOSSARY.md, docs/adr/0002-deterministic-risk-and-coverage-verdicts.md, docs/adr/0003-execution-sandbox-boundary.md
**Queries:** "how does the challenger and judge proof loop work", "when is a defect proven"

Status: proposed (depends on ADR 0003)

Prose-only debate between models does not prove a defect or verify a repair. On high-risk or disputed work, a read-only **Challenger** (without the **Builder**'s persuasive narrative) emits a concrete test snippet or policy finding, the harness executes test snippets inside the ADR 0003 sandbox, the **Builder** repairs proven defects, and the **Judge** issues a hash-bound **Verdict**.

A defect is proven only when the same protected test passes on base and fails on the candidate for the claimed reason (non-test policy/architecture findings remain valid explicit items). High-risk runs require provider diversity (refusing collapse of **Builder**, **Challenger**, and **Judge** to one **Provider**), bounded repair rounds, and an explicit call budget.
