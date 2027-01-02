import {
  Activity,
  CircleCheck,
  Clock3,
  GitMerge,
  GitCommitHorizontal,
  RotateCw,
} from "lucide-react";
import { modelResults, testModels } from "./modelChecks";
import { useEffect, useRef, useState } from "react";
import { api, Failure, type Schema } from "./api";
import "./monitor.css";

type Snapshot = Schema["Monitor"];
type Action = Schema["Decision"]["action"];
const label = (s: string) => s.replaceAll("_", " ");
const cost = (n?: string | null) => (n == null ? "Unknown cost" : "$" + n);

const rejectedEdits: Record<string, string> = {
  developer_format:
    "The Developer returned incomplete or incorrectly formatted file contents.",
  developer_path:
    "The Developer repeated a file or selected a path outside the approved edits.",
  developer_size: "A Developer file exceeded the 32 KiB limit.",
  developer_filtered:
    "The safety check blocked a file containing possible credentials or invalid text.",
};

const failures: Record<string, string> = {
  http_400:
    "OpenRouter rejected the request (400). Check the model parameters.",
  http_401:
    "OpenRouter rejected the API key (401). Check the server credential.",
  http_402:
    "OpenRouter reported insufficient credit (402). Check the key limit and balance.",
  http_403: "OpenRouter denied access (403). Check provider permissions.",
  http_404:
    "OpenRouter found no matching endpoint (404). Verify model availability and routing restrictions.",
  http_429: "OpenRouter rate limited this request (429). Wait before retrying.",
  timeout: "OpenRouter timed out.",
  invalid_response: "The model reply failed validation.",
  connection: "The worker lost its connection to OpenRouter.",
  unpriced: "OpenRouter returned a reply without a confirmed cost.",
};

function tokens(u: Schema["UsageSummary"]) {
  if (u.input_tokens == null && u.output_tokens == null) return "Unavailable";
  return ((u.input_tokens ?? 0) + (u.output_tokens ?? 0)).toLocaleString();
}

function UsageReport({ report }: { report: Schema["Completion"] }) {
  const { totals: t, roles } = report;
  return (
    <>
      <h3>Project usage</h3>
      {!t.calls ? (
        <p>No model usage recorded.</p>
      ) : (
        <>
          <small>All revisions, including planning and corrections</small>
          <dl className="usageStats">
            <div>
              <dt>{t.missing_tokens ? "Known tokens" : "Total tokens"}</dt>
              <dd>{tokens(t)}</dd>
            </div>
            <div>
              <dt>{t.missing_cost ? "Known cost" : "Total cost"}</dt>
              <dd>{cost(t.known_cost)}</dd>
            </div>
            <div>
              <dt>Model calls</dt>
              <dd>{t.calls.toLocaleString()}</dd>
            </div>
          </dl>
          <small>
            Input {t.input_tokens?.toLocaleString() ?? "unavailable"} · Output{" "}
            {t.output_tokens?.toLocaleString() ?? "unavailable"}
          </small>
          {t.missing_tokens > 0 && (
            <small>
              Missing token counts for {t.missing_tokens} of {t.calls} calls.
            </small>
          )}
          {t.missing_cost > 0 && (
            <small>
              Missing costs for {t.missing_cost} of {t.calls} calls.
            </small>
          )}
          <details className="roleUsage">
            <summary>Usage by role</summary>
            <div>
              <table aria-label="Usage by role">
                <thead>
                  <tr>
                    <th>Role</th>
                    <th>Calls</th>
                    <th>Tokens</th>
                    <th>Cost</th>
                  </tr>
                </thead>
                <tbody>
                  {roles.map((u) => (
                    <tr key={u.role}>
                      <th scope="row">{u.role === "qa" ? "QA" : u.role}</th>
                      <td>{u.calls}</td>
                      <td>
                        {tokens(u)}
                        {u.missing_tokens > 0 && "*"}
                      </td>
                      <td>
                        {cost(u.known_cost)}
                        {u.missing_cost > 0 && "*"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {(t.missing_tokens > 0 || t.missing_cost > 0) && (
              <small>* Some usage data is missing.</small>
            )}
          </details>
        </>
      )}
    </>
  );
}

function ExecutionTimer({
  snapshot,
  live,
}: {
  snapshot?: Snapshot;
  live: boolean;
}) {
  const [offset, setOffset] = useState(0);
  useEffect(() => {
    setOffset(0);
    if (!snapshot?.executing || !live) return;
    const start = performance.now();
    const id = window.setInterval(
      () => setOffset(Math.floor((performance.now() - start) / 1000)),
      1000,
    );
    return () => window.clearInterval(id);
  }, [snapshot, live]);
  const seconds = (snapshot?.execution_seconds ?? 0) + offset;
  const duration = [
    Math.floor(seconds / 3600),
    Math.floor(seconds / 60) % 60,
    seconds % 60,
  ]
    .map((n) => String(n).padStart(2, "0"))
    .join(":");
  return (
    <div
      className="executionClock"
      title="Total active worker time across all project tickets and revisions. Excludes idle time."
    >
      <Clock3 size={18} aria-hidden="true" />
      <div>
        Total execution time
        <b role="timer" aria-label="Total execution time">
          {snapshot ? duration : "—"}
        </b>
      </div>
    </div>
  );
}

function CheckResults({ checks }: { checks: Schema["CheckResult"][] }) {
  return checks.map((check) => (
    <p key={check.name}>
      {check.name} · {check.outcome}
      {check.detail && <span className="checkDetail">{check.detail}</span>}
    </p>
  ));
}

export default function Monitor({
  openManager,
  project,
  csrf,
  expire,
}: {
  openManager?: () => void;
  project: Schema["Project"];
  csrf: string;
  expire: () => void;
}) {
  const path = "projects/" + project.id;
  const [data, setData] = useState<Snapshot>();
  const [fresh, setFresh] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const ready = useRef(false),
    pending = useRef(false);
  const refresh = useRef(() => {});
  const logout = useRef(expire);
  useEffect(() => {
    logout.current = expire;
  }, [expire]);
  useEffect(() => {
    let connected = false,
      closed = false,
      last = 0,
      timer: number | undefined;
    let request: AbortController | undefined;
    const stream = new EventSource("/api/v1/" + path + "/events");
    function invalidate() {
      ready.current = false;
      setFresh(false);
      request?.abort();
      window.clearTimeout(timer);
    }
    async function read() {
      if (closed) return;
      invalidate();
      const controller = new AbortController();
      request = controller;
      try {
        const next = await api<Snapshot>(path + "/monitor", {
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        last = Math.max(last, next.timeline[0]?.sequence ?? 0);
        setData(next);
        ready.current = connected;
        setFresh(connected);
      } catch (e) {
        if (e instanceof Failure && e.status === 401) logout.current();
      }
    }
    refresh.current = () => void read();
    stream.onopen = () => {
      connected = true;
      void read();
    };
    stream.onerror = () => {
      connected = false;
      void read();
    };
    function changed(event: Event) {
      const id = Number((event as MessageEvent).lastEventId);
      if (!connected || id <= last) return;
      last = id;
      invalidate();
      timer = window.setTimeout(() => void read(), 100);
    }
    stream.addEventListener("job", changed);
    stream.addEventListener("usage", changed);
    const poll = window.setInterval(() => void read(), 15000);
    return () => {
      closed = true;
      stream.close();
      invalidate();
      window.clearInterval(poll);
    };
  }, [path]);
  const r = data?.run;
  const done = data?.completion;
  const requestInfo = r?.pending_request;
  const [availability, setAvailability] = useState("");
  useEffect(() => {
    setAvailability("");
    if (!requestInfo) return;
    const controller = new AbortController();
    const role = requestInfo.role;
    void testModels(
      { ...project.models, [role]: requestInfo.model } as Schema["Models"],
      csrf,
      controller.signal,
    )
      .then((result) => {
        if (!controller.signal.aborted)
          setAvailability(
            modelResults[result[role]] ?? modelResults.catalog_error,
          );
      })
      .catch(() => {
        if (!controller.signal.aborted)
          setAvailability(modelResults.catalog_error);
      });
    return () => controller.abort();
  }, [
    requestInfo?.invocation,
    requestInfo?.role,
    requestInfo?.model,
    csrf,
    project.models,
  ]);
  const repo =
    project.github &&
    "https://github.com/" +
      project.github.owner +
      "/" +
      project.github.repository;
  async function recordCharge(amount: string) {
    if (!r || !requestInfo || pending.current || !ready.current) return;
    if (
      !window.confirm(
        "Record $" +
          amount +
          " for request #" +
          requestInfo.invocation +
          "? This updates project spending and leaves execution paused.",
      )
    )
      return;
    pending.current = true;
    setBusy(true);
    setNotice("");
    try {
      await api(path + "/runs/" + r.id + "/charge", {
        method: "POST",
        headers: { "X-CSRF-Token": csrf, "Content-Type": "application/json" },
        body: JSON.stringify({ invocation: requestInfo.invocation, amount }),
      });
    } catch (e) {
      if (e instanceof Failure && e.status === 401) logout.current();
      else
        setNotice(
          "Could not confirm the charge. Check the amount and refresh execution.",
        );
    } finally {
      refresh.current();
      pending.current = false;
      setBusy(false);
    }
  }
  async function resumeBudget(version: string) {
    if (!ready.current || pending.current) return;
    pending.current = true;
    setBusy(true);
    setNotice("");
    try {
      await api(path + "/budget/resume", {
        method: "POST",
        body: JSON.stringify({ version }),
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      });
    } catch (e) {
      if (e instanceof Failure && e.status === 401) logout.current();
      else
        setNotice(
          "Could not resume. Check spending and the latest ticket status.",
        );
    } finally {
      refresh.current();
      pending.current = false;
      setBusy(false);
    }
  }
  async function startPlan(revision: number) {
    if (!ready.current || pending.current) return;
    pending.current = true;
    setBusy(true);
    setNotice("");
    try {
      await api(path + "/plans/" + revision + "/start", {
        method: "POST",
        headers: { "X-CSRF-Token": csrf },
      });
    } catch (e) {
      if (e instanceof Failure && e.status === 401) logout.current();
      else
        setNotice(
          "Could not confirm startup. Review the current plan and worker status.",
        );
    } finally {
      refresh.current();
      pending.current = false;
      setBusy(false);
    }
  }
  async function send(action: Action, feedback?: string) {
    if (!r || !ready.current || pending.current) return;
    pending.current = true;
    setBusy(true);
    setNotice("");
    try {
      await api(path + "/runs/" + r.id + "/actions", {
        method: "POST",
        headers: {
          "X-CSRF-Token": csrf,
          "Idempotency-Key": crypto.randomUUID(),
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          action,
          feedback,
          head: r.head,
          expected_version: r.version,
        }),
      });
    } catch (e) {
      if (e instanceof Failure && e.status === 401) logout.current();
      else
        setNotice(
          e instanceof Failure && e.status === 409
            ? action === "feedback"
              ? "Feedback could not be applied. Remove any credentials and check the current decision."
              : "Run changed. Review the latest evidence."
            : e instanceof Failure && e.status === 503
              ? "Check the server’s GitHub credential."
              : "Command outcome unknown. Verify the run before retrying.",
        );
    } finally {
      refresh.current();
      pending.current = false;
      setBusy(false);
    }
  }
  const running =
    r?.active &&
    [
      "escalating",
      "developing",
      "verifying",
      "pr_pending",
      "awaiting_merge",
    ].includes(r.state);
  return (
    <div className="planning monitor">
      <div className="executionHeader">
        <div>
          <h1>Execution</h1>
          <p role="status" className={fresh ? "connected" : ""}>
            {fresh ? "Live" : "Refreshing or disconnected · Actions disabled"}
          </p>
        </div>
        <div className="executionMetrics">
          <ExecutionTimer snapshot={data} live={fresh} />
          <div>
            Project spend<b>{data ? cost(data.known) : "—"}</b>
            {data?.unknown ? " · " + data.unknown + " unpriced calls" : ""}
          </div>
        </div>
      </div>
      {notice && <p role="alert">{notice}</p>}
      {data?.budget_version && (
        <button
          className="primary"
          disabled={busy || !fresh}
          onClick={() => void resumeBudget(data.budget_version!)}
        >
          Resume execution
        </button>
      )}
      {data && (
        <div className="planColumns">
          <section>
            {done ? (
              <>
                <div className="completionBanner">
                  <CircleCheck size={38} aria-hidden="true" />
                  <div>
                    <h2>Project complete</h2>
                    <p>
                      {done.tickets.length === 1
                        ? "1 ticket"
                        : "All " + done.tickets.length + " tickets"}
                      merged into <b>{done.branch}</b>
                    </p>
                  </div>
                </div>
                <small>
                  Revision {done.revision} · Last merge{" "}
                  {new Date(done.finished_at).toLocaleString()}
                </small>
                <UsageReport report={done} />
                <h3>Merged tickets</h3>
                <ol className="finishedTickets">
                  {done.tickets.map((t) => (
                    <li key={t.ticket_id}>
                      <GitMerge size={18} aria-hidden="true" />
                      <div>
                        <b>{t.ticket_id}</b> · {t.description}
                        {repo && (
                          <div className="finishedLinks">
                            {t.issue_number && (
                              <a
                                href={repo + "/issues/" + t.issue_number}
                                target="_blank"
                                rel="noreferrer"
                              >
                                Issue #{t.issue_number}
                              </a>
                            )}
                            {t.pr_number && (
                              <a
                                href={repo + "/pull/" + t.pr_number}
                                target="_blank"
                                rel="noreferrer"
                              >
                                Pull request #{t.pr_number}
                              </a>
                            )}
                          </div>
                        )}
                      </div>
                    </li>
                  ))}
                </ol>
                <div className="finishedLinks">
                  {openManager && (
                    <button className="primary" onClick={openManager}>
                      Open Manager &amp; plan
                    </button>
                  )}
                  {repo && (
                    <a href={repo} target="_blank" rel="noreferrer">
                      View repository
                    </a>
                  )}
                </div>
              </>
            ) : r ? (
              <>
                <div className="ticketMeta">
                  <strong className={"stateTag " + r.state}>
                    {label(r.state)}
                  </strong>
                  <span>
                    Revision {r.revision} · Attempt {r.attempt}
                    {r.attempt > 1 &&
                      (r.attempt === 5
                        ? " · Directed repair"
                        : " · Correction " + (r.attempt - 1) + " of 3")}
                  </span>
                </div>
                <h2 className="ticketTitle">
                  {r.ticket} · {(r.description ?? "").split(" — ")[0]}
                </h2>
                {r.description?.includes(" — ") && (
                  <p className="ticketText">
                    {(r.description ?? "").split(" — ").slice(1).join(" — ")}
                  </p>
                )}
                <div className="ticketMeta">
                  {r.reason ? (
                    <span>Reason · {label(r.reason)}</span>
                  ) : (
                    <span>
                      {r.role ??
                        (
                          {
                            escalating: "Architect or Manager review",
                            developing: "Developer",
                            verifying: "Checks / QA",
                            awaiting_merge: "Owner approval",
                          } as Record<string, string>
                        )[r.state] ??
                        "No active role"}
                    </span>
                  )}
                  {repo && r.issue && (
                    <a href={repo + "/issues/" + r.issue}>Issue #{r.issue}</a>
                  )}
                  {repo && r.pr && (
                    <a href={repo + "/pull/" + r.pr}>Pull request #{r.pr}</a>
                  )}
                </div>
                {requestInfo && (
                  <div role="alert">
                    <strong>
                      {requestInfo.role.toUpperCase()} · {requestInfo.model}
                    </strong>
                    <p>
                      {failures[requestInfo.failure ?? ""] ??
                        (requestInfo.failure?.startsWith("http_")
                          ? "OpenRouter returned HTTP " +
                            requestInfo.failure.slice(5)
                          : "The worker could not confirm the provider response. The original cause is unknown.")}
                    </p>
                    <p>Current model check · {availability || "Checking…"}</p>
                    <p>
                      Request #{requestInfo.invocation} ·{" "}
                      {new Date(requestInfo.created).toLocaleString()}
                    </p>
                    <ol>
                      <li>
                        Find this model and time in{" "}
                        <a
                          href="https://openrouter.ai/activity"
                          target="_blank"
                          rel="noreferrer"
                        >
                          OpenRouter activity
                        </a>{" "}
                        and verify the charge.
                      </li>
                      <li>
                        Record the exact USD charge below. Use zero only if the
                        provider confirms no charge.
                      </li>
                      <li>
                        Review your role settings before choosing Resolve and
                        resume. This can start another paid request.
                      </li>
                    </ol>
                    <form
                      key={requestInfo.invocation}
                      onSubmit={(event) => {
                        event.preventDefault();
                        void recordCharge(
                          String(
                            new FormData(event.currentTarget).get("charge"),
                          ).trim(),
                        );
                      }}
                    >
                      <label>
                        Verified charge (USD)
                        <input
                          required
                          inputMode="decimal"
                          name="charge"
                          pattern="[0-9]{1,8}([.][0-9]{1,12})?"
                          placeholder="Enter exact amount"
                        />
                      </label>
                      <button disabled={!fresh || busy} type="submit">
                        Record verified charge
                      </button>
                    </form>
                  </div>
                )}
                {r.reason === "budget" && (
                  <p role="alert">
                    Review Spending threshold (USD) in Settings. Once funds are
                    available, choose Resume execution.
                  </p>
                )}
                {(r.reason === "qa_length" || r.reason === "qa_format") && (
                  <p role="alert">
                    {r.reason === "qa_length"
                      ? "QA reached its output limit."
                      : "QA did not return a valid verdict for this commit."}{" "}
                    The cost was recorded. Review QA settings, then choose
                    Resolve and resume to retry this commit.
                  </p>
                )}
                {r.reason === "no_changes" && (
                  <div role="alert">
                    Developer returned the file unchanged. No new commit was
                    made.{" "}
                    {r.previous?.checks.some((c) => c.outcome === "failed") ? (
                      <>
                        Review the previous failed check below. If a dependency
                        needs editing, choose Design remaining tickets in
                        Manager &amp; plan. Review the proposed file changes
                        before approving the new revision. Resolve and resume
                        retries with the current permissions. Both options may
                        incur a charge.
                        {openManager && (
                          <button onClick={openManager}>
                            Open Manager &amp; plan
                          </button>
                        )}
                      </>
                    ) : (
                      <>
                        Check whether the ticket is already complete. Resolve
                        and resume tells the Developer to review unmet criteria
                        and try again. This may incur a charge.
                      </>
                    )}
                  </div>
                )}
                {r.reason && rejectedEdits[r.reason] && (
                  <p role="alert">
                    {rejectedEdits[r.reason]} No files were written. Review the
                    ticket and Developer model in Settings. Resolve and resume
                    requests a fresh reply and may incur a charge.
                  </p>
                )}
                {(r.reason === "developer_checkout" ||
                  r.reason === "developer_commit") && (
                  <p role="alert">
                    {r.reason === "developer_checkout"
                      ? "The worker could not verify the checkout after the Developer replied."
                      : "The worker could not finish saving the Developer edits. The checkout may contain partial changes."}{" "}
                    Have the operator inspect the branch, working tree and
                    permissions before resuming. Another request may incur a
                    charge.
                  </p>
                )}
                {r.reason === "infrastructure" && (
                  <p role="alert">
                    {r.developer_replied
                      ? "The Developer replied and the cost was recorded. No candidate was saved. The earlier worker did not record the exact cause. Verify the checkout before choosing Resolve and resume. A new request may incur a charge."
                      : "Check worker connectivity, GitHub access, Docker and checkout permissions. Verify any external changes before resuming."}
                  </p>
                )}
                {r.state === "escalating" && (
                  <p>
                    Three corrections did not pass. The worker is requesting a
                    decision on the next step.
                  </p>
                )}
                {r.escalation && (
                  <div>
                    <h3>
                      {r.escalation.role === "architect"
                        ? "Architect"
                        : "Manager"}{" "}
                      ·{" "}
                      {r.escalation.decision === "repair"
                        ? "Directed repair"
                        : "Owner input needed"}
                    </h3>
                    <p>{r.escalation.guidance}</p>
                    {r.escalation.owner_answer && (
                      <p>Your feedback · {r.escalation.owner_answer}</p>
                    )}
                  </div>
                )}
                {r.reason === "review_unavailable" && (
                  <p role="alert">
                    Review could not start after three corrections.{" "}
                    {r.head && !r.pr
                      ? "Once reviewer access is restored, recheck this commit. Checks run first, then QA or a reviewer. Model charges may apply."
                      : "Check the Architect and Manager settings and worker permissions."}
                  </p>
                )}
                {r.reason === "correction_exhausted" &&
                  (r.remaining_corrections > 0 ? (
                    <p role="alert">
                      This run stopped under the previous limit. Continue to
                      send the latest failure to the Developer. Up to{" "}
                      {r.remaining_corrections} corrections remain before
                      automatic review. Model calls may incur charges.
                    </p>
                  ) : (
                    <p role="alert">
                      The directed repair did not pass. Review the latest checks
                      and the decision above before changing the plan.
                    </p>
                  ))}
                {r.expired && (
                  <p role="alert">
                    Evidence expired. Verify the current head and refresh checks
                    and QA before merging.
                  </p>
                )}
                <div
                  className="candidateCard"
                  role="group"
                  aria-label="Current candidate"
                >
                  <h3>
                    <GitCommitHorizontal size={17} aria-hidden="true" />
                    Candidate
                  </h3>
                  <code>{r.head ?? "No commit yet"}</code>
                  <p>
                    {r.diff
                      ? `Files · ${r.diff.added} added · ${r.diff.modified} modified · ${r.diff.deleted} deleted`
                      : "Diff unavailable"}
                  </p>
                  <CheckResults checks={r.checks} />
                  {!r.checks.length && <p>No current checks</p>}
                  <p>
                    QA ·{" "}
                    {r.qa ??
                      (r.checks.some((c) => c.outcome === "failed")
                        ? "Skipped because checks failed"
                        : "Pending")}
                  </p>
                </div>
                {r.state === "awaiting_merge" && (
                  <p>
                    {r.approved
                      ? "Head approved · Waiting for GitHub checks"
                      : "Pending owner approval"}
                  </p>
                )}
                {!requestInfo &&
                  r.recovery_hold &&
                  ["paused", "blocked"].includes(r.state) && (
                    <p role="alert">
                      Recovery pending. Check worker activity, charges and
                      limits before resuming.
                    </p>
                  )}
                {r.reason === "checkout" && (
                  <p>
                    Preserve local edits and restore the recorded checkout
                    before resuming.
                  </p>
                )}
                <fieldset disabled={!fresh || busy}>
                  {r.active &&
                    r.state === "blocked" &&
                    r.reason === "needs_decision" &&
                    r.escalation?.decision === "ask_owner" && (
                      <form
                        key={r.id + "-" + r.version}
                        onSubmit={(event) => {
                          event.preventDefault();
                          const feedback = String(
                            new FormData(event.currentTarget).get("feedback") ??
                              "",
                          ).trim();
                          if (feedback) void send("feedback", feedback);
                        }}
                      >
                        <label>
                          Instructions for the Developer
                          <textarea name="feedback" maxLength={1024} required />
                        </label>
                        <p>
                          This authorizes one final repair within the current
                          file permissions. Model charges may apply. Leave out
                          credentials.
                        </p>
                        <button
                          className="primary"
                          type="submit"
                          disabled={r.recovery_hold}
                        >
                          Send feedback to Developer
                        </button>
                      </form>
                    )}
                  {r.active &&
                    r.state === "blocked" &&
                    r.reason === "review_unavailable" &&
                    r.head &&
                    !r.pr &&
                    !r.escalation && (
                      <button
                        className="primary"
                        disabled={r.recovery_hold}
                        onClick={() => send("reverify")}
                      >
                        <RotateCw aria-hidden="true" />
                        Recheck and resume
                      </button>
                    )}
                  {r.active &&
                    r.state === "blocked" &&
                    r.reason === "drift" &&
                    r.head && (
                      <>
                        <p>
                          Restore the reviewed branch and original base first.
                          This reruns checks and QA on the same commit.
                        </p>
                        <button
                          disabled={r.recovery_hold}
                          className="primary"
                          onClick={() => send("reverify")}
                        >
                          Reverify restored commit
                        </button>
                      </>
                    )}
                  {running && (
                    <>
                      <button onClick={() => send("pause")}>Pause</button>
                      <button onClick={() => send("cancel")}>
                        Cancel attempt
                      </button>
                    </>
                  )}
                  {r.active &&
                    r.state === "blocked" &&
                    r.reason === "correction_exhausted" &&
                    r.remaining_corrections > 0 &&
                    r.head &&
                    !r.pr && (
                      <button
                        className="primary"
                        disabled={r.recovery_hold}
                        onClick={() => send("resolve")}
                      >
                        Continue automatic corrections
                      </button>
                    )}
                  {r.active && r.resumable && r.reason !== "budget" && (
                    <>
                      <p>
                        Confirm pending work is resolved before resuming this
                        ticket.
                      </p>
                      <button
                        className="primary"
                        disabled={r.recovery_hold}
                        onClick={() => send("resolve")}
                      >
                        Resolve and resume
                      </button>
                    </>
                  )}
                  {running && r.state === "awaiting_merge" && (
                    <button
                      disabled={r.recovery_hold || r.expired || !r.head}
                      className="primary"
                      onClick={() => send("merge")}
                    >
                      Merge displayed head {r.head?.slice(0, 8)}
                    </button>
                  )}
                  {r.active &&
                    (r.state === "paused" || r.state === "blocked") && (
                      <button onClick={() => send("hold")}>
                        Record decision to keep on hold
                      </button>
                    )}
                </fieldset>
                {r.previous && (
                  <div
                    role="group"
                    aria-label="Previous candidate"
                    className="previousCandidate"
                  >
                    <h3>Previous candidate · Attempt {r.previous.attempt}</h3>
                    <code>{r.previous.head}</code>
                    <CheckResults checks={r.previous.checks} />
                    {r.previous.qa && <p>QA · {r.previous.qa}</p>}
                  </div>
                )}
                {r.history?.length > 0 && (
                  <>
                    <h3>Owner decisions</h3>
                    <ol>
                      {r.history.map((item, index) => (
                        <li key={index}>
                          <time dateTime={item.time}>
                            {new Date(item.time).toLocaleString()}
                          </time>
                          {label(item.decision)} · version {item.version}
                        </li>
                      ))}
                    </ol>
                  </>
                )}
              </>
            ) : (
              <>
                <p>{data.idle_reason ?? "No ticket running."}</p>
                {data.needs_interface && (
                  <button className="primary" onClick={openManager}>
                    Open Manager &amp; plan
                  </button>
                )}
                {data.start_revision && (
                  <button
                    className="primary"
                    disabled={!fresh || busy}
                    onClick={() => startPlan(data.start_revision!)}
                  >
                    Start execution
                  </button>
                )}
              </>
            )}
          </section>
          <section className="activityPanel">
            <h2>
              <Activity size={18} aria-hidden="true" />
              Recent activity
            </h2>
            {!data.timeline.length && <p>No activity yet.</p>}
            <ol aria-label="Recent activity" tabIndex={0}>
              {data.timeline.map((e) => (
                <li key={e.sequence}>
                  <time dateTime={e.time}>
                    {new Date(e.time).toLocaleString()}
                  </time>
                  <span>
                    {e.kind === "usage"
                      ? e.role + " · " + cost(e.cost_usd)
                      : [e.job_id, e.state, e.reason]
                          .filter(Boolean)
                          .map((x) => label(x!))
                          .join(" · ")}
                  </span>
                </li>
              ))}
            </ol>
          </section>
        </div>
      )}
    </div>
  );
}
