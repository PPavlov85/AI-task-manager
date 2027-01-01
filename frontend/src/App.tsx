import { useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  Box,
  CodeXml,
  Eye,
  EyeOff,
  KeyRound,
  Layers3,
  LogOut,
  MessageCircle,
  Plus,
  ShieldCheck,
  Workflow,
} from "lucide-react";
import { api, Failure, problem, type Schema } from "./api";
import Monitor from "./Monitor";
import Planning from "./Planning";
import Settings from "./Settings";

function Brand() {
  return (
    <div className="brand">
      <span>
        <Layers3 size={22} />
      </span>
      AI Task Manager
    </div>
  );
}
function Diagram() {
  return (
    <aside className="diagram" aria-hidden="true">
      <div className="map">
        <svg viewBox="0 0 460 460" fill="none">
          {[100, 160, 218].map((r) => (
            <circle
              key={r}
              cx="230"
              cy="230"
              r={r}
              stroke="#ffffff26"
              strokeDasharray={r === 160 ? "3 6" : "none"}
            />
          ))}
          <path
            d="M230 92V368 M92 230H368"
            stroke="#a397ff"
            strokeWidth="2"
            strokeDasharray="4 5"
          />
          {[0, 90, 180, 270].map((a) => (
            <g key={a} transform={`rotate(${a} 230 230)`}>
              <path
                d="M230 84A146 146 0 0 1 376 230"
                stroke="#bdb6ff"
                strokeWidth="1.5"
              />
              <path d="m337 118 3 16-16-3" stroke="#e0ddff" strokeWidth="2" />
              <circle cx="230" cy="167" r="4" fill="#dbd6ff" />
            </g>
          ))}
        </svg>
        <div className="hub">
          <Workflow size={42} />
        </div>
        {(
          [
            ["Manager", MessageCircle],
            ["Architect", Box],
            ["Developer", CodeXml],
            ["QA", ShieldCheck],
          ] as const
        ).map(([role, Icon], i) => (
          <div className={"node n" + i} key={role}>
            <Icon size={21} />
            {role}
          </div>
        ))}
      </div>
      <div className="caption">One workspace for your AI team</div>
    </aside>
  );
}
function Login({
  expired,
  refresh,
}: {
  expired: boolean;
  refresh: () => void;
}) {
  const [visible, toggle] = useState(false),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  async function login(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const token = new FormData(form).get("owner");
    form.reset();
    setBusy(true);
    setError("");
    try {
      await api("session", {
        method: "POST",
        headers: { Authorization: "Bearer " + token },
      });
      refresh();
    } catch (err) {
      setError(
        err instanceof Failure && err.status === 401
          ? "Invalid owner token. Try again."
          : problem(err),
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <main className="login">
      <div className="loginSide">
        <Brand />
        <form onSubmit={login}>
          <div className="eyebrow">Owner access</div>
          <h1>Sign in</h1>
          <p>Enter your owner token to open your workspace.</p>
          <label htmlFor="owner">Owner token</label>
          <div className="password">
            <KeyRound size={18} />
            <input
              id="owner"
              name="owner"
              type={visible ? "text" : "password"}
              required
              autoComplete="off"
              placeholder="Enter token"
            />
            <button
              type="button"
              aria-label={visible ? "Hide token" : "Show token"}
              onClick={() => toggle(!visible)}
            >
              {visible ? <EyeOff /> : <Eye />}
            </button>
          </div>
          {(error || expired) && (
            <p role="alert">{error || "Session expired. Sign in again."}</p>
          )}
          <button className="primary" disabled={busy}>
            {busy ? "Signing in…" : "Sign in"} <ArrowRight size={17} />
          </button>
        </form>
        <small>
          <i /> Local workspace
        </small>
      </div>
      <Diagram />
    </main>
  );
}

export default function App() {
  const cache = useQueryClient();
  const [drafts, setDrafts] = useState<Record<number, string>>({});
  function clearDraft(id: number, sent?: string) {
    setDrafts((previous) => {
      if (sent !== undefined && previous[id] !== sent) return previous;
      const next = { ...previous };
      delete next[id];
      return next;
    });
  }
  const [expired, setExpired] = useState(false);
  const [view, setView] = useState<"settings" | "plan" | "monitor">("settings");
  const [active, select] = useState<number | null>(null);
  const session = useQuery({
    queryKey: ["session"],
    queryFn: () => api<{ csrf: string }>("session"),
    staleTime: Infinity,
    retry: false,
  });
  function reset(expired: boolean) {
    cache.clear();
    setDrafts({});
    select(null);
    setView("settings");
    setExpired(expired);
    cache.setQueryData(["session"], null);
  }
  const csrf = session.data?.csrf;
  const projects = useQuery({
    queryKey: ["projects"],
    enabled: !!csrf,
    retry: false,
    queryFn: () => api<Schema["Project"][]>("projects"),
  });
  if (session.isPending) return <p className="loading">Opening workspace…</p>;
  if (
    !csrf ||
    (projects.error instanceof Failure && projects.error.status === 401)
  )
    return (
      <Login
        expired={expired || !!csrf}
        refresh={() => {
          setExpired(false);
          cache.removeQueries({ queryKey: ["projects"] });
          void session.refetch();
        }}
      />
    );
  const current = projects.data?.find((p) => p.id === active);
  return (
    <div className="workspace">
      <header>
        <Brand />
        <button
          onClick={async () => {
            try {
              await api("session", {
                method: "DELETE",
                headers: { "X-CSRF-Token": csrf },
              });
            } finally {
              reset(false);
            }
          }}
        >
          <LogOut size={16} />
          Sign out
        </button>
      </header>
      <div className="layout">
        <aside className="side">
          <div className="eyebrow">Workspace</div>
          <button
            className={active === null ? "active" : ""}
            onClick={() => {
              select(null);
              setView("settings");
            }}
          >
            <Plus />
            New project
          </button>
          {projects.data?.map((p) => (
            <button
              key={p.id}
              className={active === p.id ? "active" : ""}
              onClick={() => {
                select(p.id);
                setView("plan");
              }}
            >
              <Box />
              {p.github?.repository || "Repository " + p.repository_id}
            </button>
          ))}
        </aside>
        {projects.error ? (
          <p role="alert">{problem(projects.error)}</p>
        ) : projects.isPending ? (
          <p>Loading projects…</p>
        ) : (
          <div className="projectPage">
            {current && (
              <nav aria-label="Project views">
                <button
                  aria-pressed={view === "plan"}
                  onClick={() => setView("plan")}
                >
                  Manager & plan
                </button>
                <button
                  aria-pressed={view === "monitor"}
                  onClick={() => setView("monitor")}
                >
                  Execution
                </button>
                <button
                  aria-pressed={view === "settings"}
                  onClick={() => {
                    setView("settings");
                    void projects.refetch();
                  }}
                >
                  Settings
                </button>
              </nav>
            )}
            {current && view === "monitor" ? (
              <Monitor
                openManager={() => setView("plan")}
                key={current.id}
                project={current}
                csrf={csrf}
                expire={() => reset(true)}
              />
            ) : current && view === "plan" ? (
              <Planning
                message={drafts[current.id] ?? ""}
                setMessage={(text) =>
                  setDrafts((previous) => ({ ...previous, [current.id]: text }))
                }
                sent={() => clearDraft(current.id, drafts[current.id])}
                key={current.id}
                project={current}
                csrf={csrf}
                expire={() => reset(true)}
              />
            ) : (
              <Settings
                key={current?.id ?? 0}
                project={current}
                csrf={csrf}
                expire={() => reset(true)}
                deleted={(id) => {
                  clearDraft(id);
                  cache.setQueryData<Schema["Project"][]>(["projects"], (old) =>
                    old?.filter((p) => p.id !== id),
                  );
                  select((active) => (active === id ? null : active));
                  void projects.refetch();
                }}
                saved={(p) => {
                  cache.setQueryData<Schema["Project"][]>(
                    ["projects"],
                    (old) => [...(old ?? []).filter((x) => x.id !== p.id), p],
                  );
                  select(p.id);
                  if (!current) setView("plan");
                }}
              />
            )}
          </div>
        )}
      </div>
    </div>
  );
}
