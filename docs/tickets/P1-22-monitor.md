# [P1-22] Show execution progress, costs and owner actions

**Stage 1.5** · Manager web app  
**Depends on** — P1-15, P1-19, P1-21  
**Branch** — `feature/p1-22-monitor` from `develop`

## Outcome

Build an execution timeline with reconnect, evidence, blocked reasons and safe actions.

## Acceptance criteria

- [ ] Display current ticket, role, attempt count, diff summary, check results, GitHub links and known or unknown cost.
- [ ] Allow pause, cancellation, resolution and explicit merge of the displayed head. Show clear warnings when evidence expires.
- [ ] Resume SSE without duplicates and refresh authoritative state after reconnect. Keep user actions disabled on stale data.

## Verification

Test a lost connection, pending approval, second rejection and a changed head during merge. Verify no repeated command when the user double-clicks.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
