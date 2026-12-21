# [P1-02] Define the four typed agent contracts and offline model doubles

**Stage 1.0** · Local agent proof  
**Depends on** — P1-01  
**Branch** — `feature/p1-02-roles` from `develop`

## Outcome

Introduce PydanticAI role factories with Pydantic outputs for Brief, PlanRevision, ChangeReport and Review.

## Acceptance criteria

- [ ] Only Manager accepts user messages. Python hands a validated output to the next role.
- [ ] Use the slim OpenRouter extra and injectable scripted responses. Tests disable real model requests.
- [ ] Reject malformed results, duplicate ticket IDs, missing dependencies and cyclic plans before execution.

## Verification

Exercise a two-ticket plan offline, including an invalid review and a cyclic dependency. Verify no file changes or paid requests occur.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
