# [P1-15] Stream durable run events and usage to the owner

**Stage 1.3** · API and workflow  
**Depends on** — P1-08, P1-12, P1-14  
**Branch** — `feature/p1-15-events` from `develop`

## Outcome

Make background execution observable over HTTP even after the browser disconnects.

## Acceptance criteria

- [ ] Return stable job IDs, expose status and stream ordered SSE events with persisted sequence numbers and Last-Event-ID replay.
- [ ] Record per-role tokens, known costs, durations, retries and blocked reasons. Expose sanitized summaries only.
- [ ] Closing the client leaves work running. Verify authorization before streaming any project event.

## Verification

Disconnect halfway through a run and reconnect with the last sequence. Check for no gaps, duplicate display, secret leakage or work cancellation.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
