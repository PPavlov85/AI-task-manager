import { useEffect, useRef, useState } from "react";
import { api, Failure, type Schema } from "./api";
import "./monitor.css";

type Snapshot = Schema["Monitor"];
type Action = Schema["Decision"]["action"];
const label = (s: string) => s.replaceAll("_", " ");
const cost = (n?: string | null) => (n == null ? "Unknown cost" : "$" + n);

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
  const repo =
    project.github &&
    "https://github.com/" +
      project.github.owner +
      "/" +
      project.github.repository;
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
  async function send(action: Action) {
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
          head: r.head,
          expected_version: r.version,
        }),
      });
    } catch (e) {
      if (e instanceof Failure && e.status === 401) logout.current();
      else
        setNotice(
          e instanceof Failure && e.status === 409
            ? "Run changed. Review the latest evidence."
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
    ["developing", "verifying", "pr_pending", "awaiting_merge"].includes(
      r.state,
    );
  return (
    <div className="planning monitor">
      <h1>Execution</h1>
      <p role="status">
        {fresh ? "Live" : "Refreshing or disconnected · Actions disabled"} ·
        Project spend {data ? cost(data.known) : "…"}
        {data?.unknown ? " · " + data.unknown + " unpriced calls" : ""}
      </p>
      {notice && <p role="alert">{notice}</p>}
      {data && (
        <div className="planColumns">
          <section>
            {r ? (
              <>
                <small>
                  Revision {r.revision} · Attempt {r.attempt}
                </small>
                <h2>
                  {r.ticket} · {r.description}
                </h2>
                <strong>{label(r.state)}</strong> ·{" "}
                {r.role ??
                  (
                    {
                      developing: "developer",
                      verifying: "checks / QA",
                      awaiting_merge: "owner",
                    } as Record<string, string>
                  )[r.state] ??
                  "No active role"}
                {r.reason && <p>Reason · {label(r.reason)}</p>}
                {r.reason === "correction_exhausted" && (
                  <p role="alert">
                    Second rejection. Owner review required. No further
                    correction allowed.
                  </p>
                )}
                {r.expired && (
                  <p role="alert">
                    Evidence expired. Verify the current head and refresh checks
                    and QA before merging.
                  </p>
                )}
                {repo && (
                  <p>
                    {r.issue && (
                      <a href={repo + "/issues/" + r.issue}>Issue #{r.issue}</a>
                    )}{" "}
                    {r.pr && (
                      <a href={repo + "/pull/" + r.pr}>Pull request #{r.pr}</a>
                    )}
                  </p>
                )}
                <h3>Candidate</h3>
                <code>{r.head ?? "No commit yet"}</code>
                <p>
                  {r.diff
                    ? `Files · ${r.diff.added} added · ${r.diff.modified} modified · ${r.diff.deleted} deleted`
                    : "Diff unavailable"}
                </p>
                {r.checks.map((c) => (
                  <p key={c.name}>
                    {c.name} · {c.outcome}
                  </p>
                ))}
                {!r.checks.length && <p>No current checks</p>}
                <p>QA · {r.qa ?? "Pending"}</p>
                {r.state === "awaiting_merge" && (
                  <p>
                    {r.approved
                      ? "Head approved · Waiting for GitHub checks"
                      : "Pending owner approval"}
                  </p>
                )}
                {r.recovery_hold && ["paused", "blocked"].includes(r.state) && (
                  <p role="alert">
                    Recovery pending. Check worker activity, charges and limits
                    before resuming.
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
                    (r.state === "paused" || r.state === "blocked") && (
                      <button onClick={() => send("hold")}>
                        Record decision to keep on hold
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
                  {r.active && r.resumable && (
                    <>
                      <p>
                        Confirm pending work is resolved before resuming this
                        ticket.
                      </p>
                      <button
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
                      onClick={() => send("merge")}
                    >
                      Merge displayed head {r.head?.slice(0, 8)}
                    </button>
                  )}
                </fieldset>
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
                    Answer in Manager &amp; plan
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
          <section>
            <h2>Recent activity</h2>
            {!data.timeline.length && <p>No activity yet.</p>}
            <ol>
              {data.timeline.map((e) => (
                <li key={e.sequence}>
                  <time dateTime={e.time}>
                    {new Date(e.time).toLocaleString()}
                  </time>
                  {e.kind === "usage"
                    ? e.role + " · " + cost(e.cost_usd)
                    : [e.job_id, e.state, e.reason]
                        .filter(Boolean)
                        .map((x) => label(x!))
                        .join(" · ")}
                </li>
              ))}
            </ol>
          </section>
        </div>
      )}
    </div>
  );
}
