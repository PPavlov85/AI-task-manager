# Phase 1 implementation queue

Work in ID order, one PR at a time. Dependencies are the hard prerequisites. The initial local proof uses a disposable Git remote and the later GitHub integration uses a dedicated test repository.

## 1.0 · Local agent proof

| ID | Deliverable | Prerequisites |
|---|---|---|
| [P1-01](tickets/P1-01-cli.md) | Bootstrap the Python CLI and disposable Git fixture | Start here |
| [P1-02](tickets/P1-02-roles.md) | Define the four typed agent contracts and offline model doubles | P1-01 |
| [P1-03](tickets/P1-03-proof-runner.md) | Apply a fixture patch and run a network-isolated test | P1-01 |
| [P1-04](tickets/P1-04-proof-flow.md) | Prove plan approval, QA rejection and one correction offline | P1-02, P1-03 |
| [P1-05](tickets/P1-05-openrouter.md) | Run a capped live OpenRouter proof with per-role model selection | P1-04 |

## 1.1 · Durable foundation

| ID | Deliverable | Prerequisites |
|---|---|---|
| [P1-06](tickets/P1-06-foundation.md) | Establish application boundaries, configuration and CI | P1-05 |
| [P1-07](tickets/P1-07-postgres.md) | Persist projects, revisions, jobs, runs and evidence | P1-06 |
| [P1-08](tickets/P1-08-worker.md) | Claim queued work and recover expired worker leases | P1-07 |

## 1.2 · Role and workspace controls

| ID | Deliverable | Prerequisites |
|---|---|---|
| [P1-09](tickets/P1-09-context.md) | Isolate role prompts, model choices and project context | P1-06, P1-07 |
| [P1-10](tickets/P1-10-workspace.md) | Create dedicated ticket checkouts and guarded file tools | P1-06, P1-07 |
| [P1-11](tickets/P1-11-checks.md) | Implement the trusted Docker check registry | P1-03, P1-10 |

## 1.3 · API and workflow

| ID | Deliverable | Prerequisites |
|---|---|---|
| [P1-12](tickets/P1-12-projects-api.md) | Expose owner authentication and project settings through FastAPI | P1-07, P1-09 |
| [P1-13](tickets/P1-13-planning.md) | Build Manager chat and whole-plan approval | P1-08, P1-12 |
| [P1-14](tickets/P1-14-workflow.md) | Enforce ticket transitions and preserve recovery state | P1-08, P1-11, P1-13 |
| [P1-15](tickets/P1-15-events.md) | Stream durable run events and usage to the owner | P1-08, P1-12, P1-14 |

## 1.4 · GitHub integration

| ID | Deliverable | Prerequisites |
|---|---|---|
| [P1-16](tickets/P1-16-github-access.md) | Validate GitHub access to the target repository and Project | P1-12 |
| [P1-17](tickets/P1-17-publish.md) | Publish approved tickets to Issues and GitHub Projects once | P1-13, P1-16 |
| [P1-18](tickets/P1-18-pull-request.md) | Push a reviewed candidate and open one pull request | P1-14, P1-16, P1-17 |
| [P1-19](tickets/P1-19-merge.md) | Implement manual merge and verified automatic merge | P1-18 |

## 1.5 · Manager web app

| ID | Deliverable | Prerequisites |
|---|---|---|
| [P1-20](tickets/P1-20-web.md) | Bootstrap the web app and project settings | P1-12, P1-16 |
| [P1-21](tickets/P1-21-plan-ui.md) | Deliver the Manager chat and editable plan review | P1-13, P1-20 |
| [P1-22](tickets/P1-22-monitor.md) | Show execution progress, costs and owner actions | P1-15, P1-19, P1-21 |

## 1.6 · Autonomous execution

| ID | Deliverable | Prerequisites |
|---|---|---|
| [P1-23](tickets/P1-23-autorun.md) | Connect the worker to real adapters and enforce project limits | P1-09, P1-14, P1-17, P1-19 |
| [P1-24](tickets/P1-24-recovery.md) | Reconcile interruptions and provide owner recovery controls | P1-22, P1-23 |

## 1.7 · Release validation

| ID | Deliverable | Prerequisites |
|---|---|---|
| [P1-25](tickets/P1-25-e2e.md) | Validate the complete workflow in repeatable offline CI | P1-24 |
| [P1-26](tickets/P1-26-release.md) | Run the opt-in live acceptance trial and document local operation | P1-25 |
