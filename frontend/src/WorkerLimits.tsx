import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Gauge, Play, RefreshCw, RotateCcw } from "lucide-react";
import { api, Failure, type Schema } from "./api";

type Props = { project: number; csrf: string; expire: () => void };
type Usage = Schema["UsageView"];
const fields = [
  ["request_limit", "AI requests", "requests"],
  ["tool_limit", "Tool calls", "tools"],
  ["seconds_limit", "Runtime (seconds)", "seconds"],
] as const;

export default function WorkerLimits(props: Props) {
  const path = "projects/" + props.project + "/worker-limits";
  const query = useQuery({
    queryKey: ["worker-limits", props.project],
    queryFn: ({ signal }) => api<Usage | null>(path, { signal }),
    retry: false,
    refetchOnWindowFocus: false,
    refetchInterval: (q) => (q.state.data?.busy ? 4000 : false),
    gcTime: 0,
  });
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const data = query.data;

  async function refreshUsage() {
    setError("");
    setNotice("");
    const result = await query.refetch();
    if (result.isError) {
      if (result.error instanceof Failure && result.error.status === 401)
        props.expire();
      return;
    }
    const unchanged = data?.version === result.data?.version;
    setNotice(
      unchanged
        ? "Usage refreshed. No changes."
        : "Usage refreshed. Latest worker limits and counters loaded.",
    );
  }

  async function resetUsage(form: HTMLFormElement) {
    if (!data || saving || query.isFetching || data.busy || data.ticket) return;
    const values = new FormData(form);
    if (fields.some(([name]) => Number(values.get(name)) !== data[name])) {
      setError("Save your limit changes or undo them before resetting usage.");
      return;
    }
    if (
      !window.confirm(
        "Reset worker usage to zero? This clears " +
          data.requests +
          " AI requests, " +
          data.tools +
          " tool calls and " +
          data.seconds +
          " seconds. Limits, project history and OpenRouter charges stay unchanged. Execution will not start.",
      )
    )
      return;
    setSaving(true);
    setError("");
    setNotice("");
    try {
      await api<Usage>(path + "/reset", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": props.csrf,
        },
        body: JSON.stringify({
          version: data.version,
        } satisfies Schema["ResetUsage"]),
      });
      setNotice(
        "Worker counters reset to zero. Limits and spending history are unchanged.",
      );
      await query.refetch();
    } catch (e) {
      if (e instanceof Failure && e.status === 401) return props.expire();
      setError(
        e instanceof Failure && e.status === 409
          ? "Usage changed or a ticket is still open. Refresh usage and wait for execution to finish."
          : "Could not confirm the reset. Refresh usage before retrying.",
      );
    } finally {
      setSaving(false);
    }
  }

  async function save(form: HTMLFormElement, resume: boolean) {
    if (!data || saving || query.isFetching || !form.reportValidity()) return;
    const values = new FormData(form);
    const command: Schema["Change"] = {
      version: data.version,
      request_limit: Number(values.get("request_limit")),
      tool_limit: Number(values.get("tool_limit")),
      seconds_limit: Number(values.get("seconds_limit")),
      resume,
    };
    setNotice("");
    setError("");
    if (resume && fields.some(([key, , used]) => command[key] <= data[used])) {
      setError(
        "Increase each exhausted limit above its current usage before resuming.",
      );
      return;
    }
    if (
      resume &&
      !window.confirm(
        "Resume revision " +
          data.revision +
          (data.ticket ? " · " + data.ticket : "") +
          "? The worker can make paid requests using the saved project settings.",
      )
    )
      return;
    setSaving(true);
    try {
      await api<Usage>(path, {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": props.csrf,
        },
        body: JSON.stringify(command),
      });
      setNotice(
        resume
          ? "Worker resumed. Follow progress in Execution."
          : data.budget_stop
            ? "Limits saved. Execution remains paused."
            : "Worker limits saved.",
      );
      await query.refetch();
    } catch (e) {
      if (e instanceof Failure && e.status === 401) return props.expire();
      setError(
        e instanceof Failure && e.status === 409
          ? "Refresh usage. Check the approved plan, pending work and remaining budget before retrying."
          : "Could not confirm the change. Refresh usage before retrying.",
      );
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="workerLimits">
      <h2>
        <Gauge />
        Worker limits
      </h2>
      {query.isPending ? (
        <small>Loading usage…</small>
      ) : query.isError ? (
        <p role="alert">Could not load worker usage.</p>
      ) : !data?.version ? (
        <small>Configure a worker for this project to enable limits.</small>
      ) : (
        <form
          key={data.version}
          onChange={() => {
            setError("");
            setNotice("");
          }}
          onSubmit={(e) => {
            e.preventDefault();
            void save(e.currentTarget, false);
          }}
        >
          <small>
            Usage accumulates across revisions. Changing limits preserves usage
            and both the project and OpenRouter spending caps.
          </small>
          <div className="grid">
            {fields.map(([name, label, used]) => (
              <label key={name}>
                {label}
                <input
                  aria-label={label}
                  type="number"
                  step="1"
                  required
                  name={name}
                  disabled={data.busy || saving}
                  min={Math.max(1, data[used])}
                  max={2147483647}
                  defaultValue={data[name]}
                />
                <small className={data[used] >= data[name] ? "exhausted" : ""}>
                  {data[used]} of {data[name]} used
                  {data[used] >= data[name] ? " · Limit reached" : ""}
                </small>
              </label>
            ))}
          </div>
          {data.busy && (
            <p>Waiting for worker activity or a pending request to finish.</p>
          )}
          {data.budget_stop && (
            <p>
              Execution paused. Increase any exhausted limits before resuming.
            </p>
          )}
          {!data.spending_available && (
            <p>
              Check the saved spending threshold and any unconfirmed charges in
              Execution.
            </p>
          )}
          <div className="limitActions">
            <button
              disabled={saving || query.isFetching || data.busy}
              className={data.budget_stop ? "" : "primary"}
            >
              Save limits
            </button>
            {data.budget_stop && (
              <button
                className="primary"
                type="button"
                disabled={
                  saving ||
                  query.isFetching ||
                  data.busy ||
                  !data.spending_available ||
                  !data.revision
                }
                onClick={(e) => void save(e.currentTarget.form!, true)}
              >
                <Play />
                Save and resume
              </button>
            )}
            <button
              type="button"
              disabled={
                saving ||
                query.isFetching ||
                data.busy ||
                !!data.ticket ||
                !(data.requests || data.tools || data.seconds)
              }
              onClick={(e) => void resetUsage(e.currentTarget.form!)}
            >
              <RotateCcw /> Reset usage
            </button>
          </div>
          {data.ticket && (
            <small>
              Reset is available once the active ticket is finished.
            </small>
          )}
        </form>
      )}
      {error && <p role="alert">{error}</p>}
      {notice && <p role="status">{notice}</p>}
      <button
        className="refreshLimits"
        type="button"
        disabled={saving || query.isFetching}
        onClick={() => void refreshUsage()}
      >
        <RefreshCw />
        {query.isFetching ? "Refreshing usage…" : "Refresh usage"}
      </button>
    </section>
  );
}
