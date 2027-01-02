import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  ArrowDown,
  ArrowUp,
  Check,
  ClipboardList,
  ExternalLink,
  Lock,
  MessageCircle,
  Send,
} from "lucide-react";
import { api, Failure, type Schema } from "./api";
import "./planning.css";

type View = Schema["PlanningView"];
type Ticket = Schema["Ticket"];
type Composer = { message: string; setMessage: (text: string) => void };
type Props = Composer & {
  sent: () => void;
  project: Schema["Project"];
  csrf: string;
  expire: () => void;
};
const managerErrors: Record<string, string> = {
  generation_length:
    "The reply reached its output limit. Review the role’s maximum tokens and reasoning in Settings before retrying.",
  architect_build:
    "The web build needs a root package.json ticket and supported package versions. Ask the Manager for the isolated build catalog, then regenerate the plan.",
  architect_ids:
    "The Architect returned the wrong ticket IDs. Ask the Manager to preserve the remaining IDs, then choose Design remaining tickets.",
  architect_json:
    "The Architect returned incomplete or invalid JSON. Check the finish reason in OpenRouter activity before retrying. Another request may incur a charge.",
  architect_unchanged_scope:
    "The Architect did not preserve the failed check and extend file permissions. The ticket is still paused. Discuss the dependency that needs editing, then choose Design remaining tickets. Use Resolve and resume if the existing permissions are sufficient.",
  architect_scope:
    "The Architect proposed an unsupported file, check or dependency. Check that extra edits are limited to direct dependencies covered by the built-in check.",
  architect_empty:
    "No published tickets remain to design. Generate a new plan for additional work.",
  architect_changed:
    "The active work changed during design. Reload the plan and review the current ticket.",
  architect_source:
    "The Architect could not read the selected project files. Check GitHub access and the target branch.",
  architect_busy:
    "Finish or resolve the active work before replacing the plan. No model request was sent.",
  architect_model:
    "The Architect model is missing, unavailable or lacks JSON support. Open Settings → Test models and save a supported Architect model.",
  plan_invalid:
    "The Architect returned an invalid file, check or ticket plan. Discuss the requirements with the Manager and generate again. The existing plan is unchanged.",
  conversation_empty: "Discuss the requirements with the Manager first.",
  manager_interrupted:
    "An earlier request was interrupted. Check OpenRouter activity for charges before clearing it.",
  manager_save:
    "The Manager reply could not be saved. Check OpenRouter activity before sending again.",
  manager_abandoned:
    "The interrupted request was cleared. You can send your message again.",
  provider_timeout:
    "OpenRouter timed out. Check activity before resending because the request may have been billed.",
  provider_invalid:
    "OpenRouter returned an unexpected response. Check activity before trying again.",
  provider_empty: "OpenRouter returned an empty reply. Try a shorter question.",
  reply_filtered:
    "The Manager’s reply may contain a credential. This exchange wasn’t saved. Resend your message and ask the Manager to omit keys and passwords.",
  key_check:
    "Could not verify the OpenRouter key. Check connectivity and try again.",
  openrouter_400:
    "OpenRouter rejected the request (400). Try a shorter message or check model settings.",
  openrouter_401:
    "OpenRouter rejected the API key (401). Check the server key.",
  openrouter_402:
    "OpenRouter reported insufficient credit (402). Check the balance and key limit.",
  openrouter_403:
    "OpenRouter denied access (403). Check model permissions and provider policies.",
  openrouter_404:
    "OpenRouter found no matching endpoint (404). Check model availability and privacy settings.",
  openrouter_429:
    "OpenRouter rate limit reached (429). Wait before trying again.",
  manager_pending:
    "An earlier Manager request is pending. Refresh the conversation. If it stays pending, check its provider activity.",
  project_budget:
    "The project spending threshold has been reached. Review the threshold in Settings.",
  provider_uncapped:
    "This OpenRouter key has no spending limit. Set a key limit at or below the project's spending threshold.",
  provider_reset:
    "This OpenRouter key resets automatically. Use a key with a non-resetting spending limit.",
  provider_exhausted:
    "The OpenRouter key has no remaining allowance. Review its usage and limit in OpenRouter.",
  provider_over_cap:
    "The OpenRouter key limit exceeds the project's saved spending threshold. Lower the key limit or review the threshold in Settings.",
  provider_budget:
    "The OpenRouter key failed the budget check. Review its remaining credit and spending cap.",
  manager_project:
    "The trial Manager is configured for a different project. Reconnect it to this project.",
  manager_context:
    "The conversation and plan exceed the Manager context limit. Shorten the message or reduce the plan.",
  provider_unconfirmed:
    "The provider request could not be confirmed. Check OpenRouter activity before retrying.",
  cost_unknown:
    "OpenRouter returned no confirmed cost. Check provider activity before retrying.",
};
type Pending = Action | "recover" | "redesign" | null;

type Action =
  | "sync"
  | "browser"
  | "desktop"
  | "generate"
  | "discussion"
  | "message"
  | "edit"
  | "approve"
  | "refuse";

export default function Planning({
  project,
  csrf,
  expire,
  message,
  setMessage,
  sent,
}: Props) {
  const base = "projects/" + project.id;
  const [generation, reload] = useState(0);
  const [pending, setPending] = useState<Pending>(null);
  const busy = pending !== null;
  const [conflict, setConflict] = useState(false);
  const [error, setError] = useState("");
  const key = useRef({ data: "", id: "" });
  const query = useQuery({
    queryKey: ["planning", project.id],
    queryFn: ({ signal }) => api<View>(base + "/planning", { signal }),
    retry: false,
    refetchInterval: busy ? false : 4000,
    refetchOnWindowFocus: true,
    gcTime: 0,
  });
  useEffect(() => {
    if (query.error instanceof Failure && query.error.status === 401) expire();
  }, [query.error, expire]);
  async function refresh() {
    const result = await query.refetch();
    if (result.isSuccess) {
      setConflict(false);
      setError("");
      reload((x) => x + 1);
    }
  }
  async function recoverDiscussion() {
    setPending("recover");
    try {
      await api(base + "/discussion/recover", {
        method: "POST",
        headers: { "X-CSRF-Token": csrf },
      });
      key.current.data = "";
      setError("");
    } catch (err) {
      if (err instanceof Failure && err.status === 401) expire();
      else
        setError(
          "Could not clear this request. Reload the conversation and check its status.",
        );
    } finally {
      setPending(null);
    }
  }
  async function command(
    action: Action,
    version: number,
    revision: number | null,
    payload: object,
  ) {
    if (busy || conflict || query.isError) return;
    setPending(
      action === "generate" && "keep_tickets" in payload && payload.keep_tickets
        ? "redesign"
        : action,
    );
    setError("");
    const path =
      base +
      (action === "sync"
        ? "/ticket-updates"
        : action === "browser" || action === "desktop"
          ? "/interface/" + action
          : action === "generate"
            ? "/plans/generate"
            : action === "discussion"
              ? "/discussion"
              : action === "message"
                ? "/messages"
                : "/plans/" +
                  revision +
                  (action === "edit" ? "" : "/" + action));
    const body = JSON.stringify({ ...payload, expected_version: version });
    if (key.current.data !== path + body)
      key.current = { data: path + body, id: crypto.randomUUID() };
    try {
      await api(path, {
        method: action === "edit" ? "PUT" : "POST",
        body,
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": key.current.id,
          "X-CSRF-Token": csrf,
        },
      });
      if (action === "discussion" || action === "message") sent();
      await refresh();
    } catch (err) {
      if (err instanceof Failure && err.status === 401) {
        expire();
        return;
      }
      if (
        (action === "discussion" || action === "generate") &&
        err instanceof Failure &&
        err.status === 503
      ) {
        key.current.data = "";
        const status = /^openrouter_([45]\d{2})$/.exec(err.message);
        setError(
          managerErrors[err.message] ??
            (status
              ? "OpenRouter returned error " +
                status[1] +
                ". Check provider activity before retrying."
              : "Manager unavailable. Check the server configuration."),
        );
        return;
      }
      if (
        action === "sync" &&
        !(err instanceof Failure && err.status === 409)
      ) {
        setError(
          err instanceof Failure && err.message === "issue_changed"
            ? "A GitHub issue changed. Compare its text with the approved plan before retrying."
            : "GitHub sync incomplete. Check access and retry. Execution is paused.",
        );
        return;
      }
      if (err instanceof Failure && err.status === 409) setConflict(true);
      else
        setError(
          err instanceof Failure && err.status === 503
            ? (managerErrors[err.message] ??
                "Manager unavailable. Check the server configuration.")
            : err instanceof Failure && err.status === 422
              ? action === "edit"
                ? err.message === "dependency_cycle"
                  ? "Remove the cycle in the ticket dependencies."
                  : "Check ticket descriptions, acceptance checks and dependencies."
                : "Check your message and keep it within 2,048 characters."
              : action === "discussion"
                ? "The app could not confirm the Manager response. Refresh the conversation and check OpenRouter activity before resending."
                : "Could not confirm the change. Retry or reload the plan.",
        );
    } finally {
      setPending(null);
    }
  }
  return (
    <main className="planning">
      <div className="eyebrow">Project workspace</div>
      <h1>
        {project.github
          ? project.github.owner + "/" + project.github.repository
          : "Repository " + project.repository_id}
      </h1>
      {query.isPending && <p role="status">Loading conversation…</p>}
      {query.isError && (
        <div role="alert">
          Could not load the latest plan.{" "}
          <button onClick={() => void refresh()}>Retry</button>
        </div>
      )}
      {error && (
        <div
          role="alert"
          ref={(node) => node?.scrollIntoView?.({ block: "nearest" })}
        >
          {error}
          {error === managerErrors.manager_interrupted && (
            <button disabled={busy} onClick={recoverDiscussion}>
              Clear interrupted request
            </button>
          )}
        </div>
      )}
      {query.data && (
        <Review
          key={generation}
          message={message}
          setMessage={setMessage}
          data={query.data}
          busy={busy || query.isError}
          pending={pending}
          conflict={conflict}
          refresh={refresh}
          command={command}
        />
      )}
    </main>
  );
}

function Review({
  message,
  setMessage,
  data,
  busy,
  pending,
  conflict,
  refresh,
  command,
}: Composer & {
  data: View;
  busy: boolean;
  pending: Pending;
  conflict: boolean;
  refresh: () => Promise<void>;
  command: (a: Action, v: number, r: number | null, p: object) => Promise<void>;
}) {
  const [initial] = useState(data);
  const stale =
    conflict ||
    initial.version !== data.version ||
    initial.revision !== data.revision;
  const view = stale ? initial : data;
  const { turns, revision, status, version, tickets, github } = view;
  const [editing, edit] = useState<Ticket[] | null>(null);
  const [revisionConsent, setRevisionConsent] = useState<number | null>(null);
  const [checked, confirm] = useState(false);
  const history = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (history.current)
      history.current.scrollTop = history.current.scrollHeight;
  }, [turns.length]);
  const locked = stale || busy;
  const unsent = !!message.trim();
  const needsDiscussion =
    view.complete && turns.at(-1)?.owner === "Execution update";
  const publicationBusy =
    status === "approved" &&
    (view.publication === "queued" || view.publication === "running");
  const cannotDesign =
    locked ||
    view.design_blocked ||
    publicationBusy ||
    !!editing ||
    unsent ||
    !turns.length;
  const editable = tickets.map(
    ({ ticket_id, description, acceptance_criteria, dependencies }) => ({
      ticket_id,
      description,
      acceptance_criteria,
      dependencies,
    }),
  );
  const act = (action: Action, payload: object = {}) =>
    void command(action, version, revision, payload);
  function change(i: number, values: Partial<Ticket>) {
    edit(
      (current) =>
        current?.map((t, index) => (i === index ? { ...t, ...values } : t)) ??
        null,
    );
  }
  function shift(index: number, offset: number) {
    if (!editing) return;
    const next = [...editing];
    const [ticket] = next.splice(index, 1);
    next.splice(index + offset, 0, ticket);
    edit(next);
  }
  const count = tickets.filter((t) => t.published).length;
  const ready =
    !locked &&
    status === "approved" &&
    view.ready &&
    view.publication === "done" &&
    count === tickets.length &&
    count > 0;
  const board =
    github &&
    "https://github.com/" +
      (github.owner_type === "user" ? "users" : "orgs") +
      "/" +
      github.owner +
      "/projects/" +
      github.project_number;
  return (
    <>
      {stale && (
        <div role="alert">
          This plan changed elsewhere. Review the latest revision before
          continuing. Reloading discards unsaved edits.
          <button onClick={() => void refresh()}>Reload plan</button>
        </div>
      )}
      <div className="planColumns">
        <section className="conversation">
          <h2>
            <MessageCircle />
            Manager
          </h2>
          <div
            className="history"
            ref={history}
            role="log"
            aria-label="Conversation"
          >
            {!turns.length && (
              <p>
                Describe the change you want to make. Put each requirement on a
                separate line to draft multiple tickets.
              </p>
            )}
            {turns.map(({ owner, manager }, i) => (
              <div key={i}>
                <div className="bubble owner">
                  <strong>You</strong>
                  <p>{owner}</p>
                </div>
                <div className="bubble">
                  <strong>Manager</strong>
                  {typeof manager === "string" ? (
                    <p>{manager}</p>
                  ) : (
                    <>
                      <p>{manager.goal}</p>
                      {manager.requirements.length > 0 &&
                        manager.requirements.join("\n") !== manager.goal && (
                          <ul>
                            {manager.requirements.map((req, j) => (
                              <li key={j}>{req}</li>
                            ))}
                          </ul>
                        )}
                    </>
                  )}
                </div>
              </div>
            ))}
            {view.needs_interface && (
              <div className="bubble">
                <strong>Manager</strong>
                <p>
                  Where should the calculator run? Choose a browser app or a
                  Python desktop window. You can ask me about the options below.
                </p>
                <button
                  type="button"
                  disabled={locked || !!editing || !!message.trim()}
                  onClick={() => act("browser")}
                >
                  Browser · HTML, CSS and JavaScript
                </button>
                <button
                  type="button"
                  disabled={locked || !!editing || !!message.trim()}
                  onClick={() => act("desktop")}
                >
                  Desktop · Python and Tkinter
                </button>
              </div>
            )}
          </div>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (!locked && !editing && message.trim())
                act(view.discussion ? "discussion" : "message", {
                  message: message.trim(),
                });
            }}
          >
            <label>
              Message Manager
              <textarea
                rows={4}
                maxLength={2048}
                value={message}
                onChange={(e) => setMessage(e.target.value)}
                placeholder="Describe a change…"
                disabled={locked || !!editing}
              />
            </label>
            <small>
              {needsDiscussion
                ? "All tickets are merged. Discuss new requirements with the Manager to generate another plan."
                : view.discussion
                  ? "The Architect can propose new files and folders from this conversation. Review the paths, dependencies and checks before approving."
                  : "Offline planner · Each message creates a new draft."}
            </small>
            <button
              className="primary"
              disabled={locked || !!editing || !message.trim()}
            >
              <Send />
              {view.discussion ? "Discuss with Manager" : "Send message"}
            </button>
            {view.discussion &&
              status === "approved" &&
              !view.complete &&
              !view.redesign_only && (
                <label>
                  <input
                    type="checkbox"
                    checked={revisionConsent === version}
                    disabled={locked || !!editing}
                    onChange={(e) =>
                      setRevisionConsent(e.target.checked ? version : null)
                    }
                  />
                  Allow requirement changes discussed in chat for this draft
                </label>
              )}
            {view.discussion && (
              <button
                className="primary"
                type="button"
                disabled={
                  cannotDesign ||
                  view.redesign_only ||
                  needsDiscussion ||
                  !!view.updates ||
                  view.needs_interface
                }
                onClick={() => {
                  if (
                    !revision ||
                    window.confirm(
                      "Ask the Architect for a new plan using saved chat and selected source files? A valid draft replaces the current plan, pauses publication and retires any unchanged attempt without a commit.",
                    )
                  )
                    act(
                      "generate",
                      revisionConsent === version
                        ? { revise_requirements: true }
                        : {},
                    );
                }}
              >
                <ClipboardList aria-hidden="true" />
                {pending === "generate" ? (
                  <span role="status">Generating plan… Please wait.</span>
                ) : (
                  "Generate plan from conversation"
                )}
              </button>
            )}
          </form>
        </section>
        <section className="review">
          <h2>
            <ClipboardList />
            Plan review
          </h2>
          {revision === null ? (
            <div className="empty">
              <ClipboardList size={32} />
              <h3>No plan yet</h3>
              <p>Send a message to draft your first plan.</p>
            </div>
          ) : (
            <>
              <div className="revision">
                <strong>Revision {revision}</strong>
                <span>
                  {tickets.length} {tickets.length === 1 ? "ticket" : "tickets"}
                </span>
                <b>{status}</b>
              </div>
              {view.architecture && (
                <div className="architecture">
                  <strong>Architecture</strong>
                  <p>{view.architecture.summary}</p>
                  {Object.values(view.architecture.work).some((spec) =>
                    ["web.install", "web.build"].includes(spec.check),
                  ) && (
                    <div className="buildNotice">
                      <strong>Isolated Docker build</strong>
                      <p>
                        Approval allows the listed dependencies to be installed
                        in a temporary container. Builds run offline with
                        install scripts disabled. The container and its output
                        are discarded after each check.
                      </p>
                    </div>
                  )}
                  <h3>Proposed files and checks</h3>
                  <ul className="designFiles">
                    {Object.entries(view.architecture.work).map(
                      ([id, spec]) => (
                        <li key={id}>
                          <span>
                            {id} ·{" "}
                            {spec.operation === "create" ? "Create" : "Edit"}
                          </span>
                          <code>{spec.path}</code>
                          <small>{spec.check}</small>
                          {spec.edit_files?.map((path) => (
                            <small key={path}>Also edit {path}</small>
                          ))}
                          {spec.packages?.map((pkg) => (
                            <small key={pkg}>Dependency · {pkg}</small>
                          ))}
                        </li>
                      ),
                    )}
                  </ul>
                  <small>
                    Approval authorizes only the listed file changes and checks.
                    Missing folders are created automatically. Discuss design
                    changes with the Manager and regenerate before approval.
                  </small>
                </div>
              )}
              {status === "refused" && (
                <p className="warning">
                  Revision refused. Create a new draft before approval.
                </p>
              )}
              {status === "approved" && (
                <div className="publication" role="status">
                  <strong>Publication · {view.publication ?? "waiting"}</strong>
                  <progress
                    aria-label="Tickets published"
                    max={tickets.length || 1}
                    value={count}
                  />
                  <div>
                    {count} of {tickets.length} published
                  </div>
                  {board && (
                    <a href={board} target="_blank" rel="noreferrer">
                      GitHub Project <ExternalLink size={14} />
                    </a>
                  )}
                  {view.ready && view.discussion && (
                    <button
                      className="primary"
                      disabled={
                        !ready ||
                        cannotDesign ||
                        view.complete ||
                        view.needs_interface
                      }
                      onClick={() => {
                        if (
                          window.confirm(
                            "Design the remaining tickets? For a failed calculator integration with a known server dependency, the app can draft edits to index.html and server.js locally for free. Other designs use the Architect, selected source files and saved conversation. Ticket text and dependencies stay fixed. A valid draft stops any paused ticket whose latest attempt made no changes. Earlier failed commits and checks stay in its history. Review all file permissions before approving and restarting. The Architect request may incur a charge.",
                          )
                        )
                          act("generate", { keep_tickets: true });
                      }}
                    >
                      <ClipboardList aria-hidden="true" />
                      {pending === "redesign" ? (
                        <span role="status">Generating plan… Please wait.</span>
                      ) : (
                        "Design remaining tickets"
                      )}
                    </button>
                  )}
                  {view.publication === "paused" && (
                    <p>
                      Publication is paused. Review the publication job before
                      resuming.
                    </p>
                  )}
                </div>
              )}
              {view.updates && (
                <p className="warning">
                  Review the highlighted additions for all tickets. Approval
                  updates the existing GitHub issues and creates a new plan
                  revision. Start execution separately.
                </p>
              )}
              <fieldset disabled={locked || unsent}>
                {(editing ?? tickets).map((ticket, i) => {
                  const design = view.architecture?.work[ticket.ticket_id];
                  const issue = tickets.find(
                    (t) => t.ticket_id === ticket.ticket_id,
                  )?.issue_number;
                  return (
                    <article key={ticket.ticket_id}>
                      <div className="ticketHeading">
                        <span>{i + 1}</span>
                        <strong>{ticket.ticket_id}</strong>
                        {editing && !view.architecture ? (
                          <>
                            <button
                              aria-label={"Move " + ticket.ticket_id + " up"}
                              disabled={!i}
                              onClick={() => shift(i, -1)}
                            >
                              <ArrowUp />
                            </button>
                            <button
                              aria-label={"Move " + ticket.ticket_id + " down"}
                              disabled={i === tickets.length - 1}
                              onClick={() => shift(i, 1)}
                            >
                              <ArrowDown />
                            </button>
                          </>
                        ) : issue && github ? (
                          <a
                            href={`https://github.com/${github.owner}/${github.repository}/issues/${issue}`}
                            target="_blank"
                            rel="noreferrer"
                          >
                            #{issue}
                            <ExternalLink size={14} />
                          </a>
                        ) : null}
                      </div>
                      {design ? (
                        <div className="technicalScope">
                          <strong>
                            {design.operation === "create" ? "Create" : "Edit"}{" "}
                            <code>{design.path}</code>
                          </strong>
                          {design.edit_files?.map((name) => (
                            <p key={name}>
                              <strong>
                                Also edit <code>{name}</code>
                              </strong>
                            </p>
                          ))}
                          {design.read_files?.map((name) => (
                            <p key={name}>
                              Read only · <code>{name}</code>
                            </p>
                          ))}
                          {design.check === "web.install" && (
                            <p>
                              Verify package.json and install the approved
                              versions in Docker.
                            </p>
                          )}
                          {design.check === "web.build" && (
                            <p>
                              Bundle this entry with its approved imports and
                              check TypeScript types where applicable.
                            </p>
                          )}
                          {design.check === "node.manifest" && (
                            <p>
                              Checks validate the approved dependency versions
                              offline. Packages are not installed.
                            </p>
                          )}
                          {design.check === "web.static" && (
                            <p>
                              This check verifies file structure. Visual
                              behavior needs a separate review.
                            </p>
                          )}
                          <p>{design.instructions}</p>
                          <small>Required check · {design.check}</small>
                        </div>
                      ) : (
                        view.architecture && (
                          <small>Completed in an earlier revision</small>
                        )
                      )}
                      {editing && (!view.architecture || design) ? (
                        <>
                          <label>
                            Description for {ticket.ticket_id}
                            <textarea
                              value={ticket.description}
                              onChange={(e) =>
                                change(i, { description: e.target.value })
                              }
                            />
                          </label>
                          <label>
                            Acceptance checks for {ticket.ticket_id} (one per
                            line)
                            <textarea
                              value={ticket.acceptance_criteria.join("\n")}
                              onChange={(e) =>
                                change(i, {
                                  acceptance_criteria:
                                    e.target.value.split("\n"),
                                })
                              }
                            />
                          </label>
                          {!view.architecture && editing.length > 1 && (
                            <fieldset>
                              <legend>
                                Dependencies for {ticket.ticket_id}
                              </legend>
                              {editing
                                .filter((t) => t !== ticket)
                                .map(({ ticket_id: id }) => (
                                  <label className="tick" key={id}>
                                    <input
                                      type="checkbox"
                                      checked={ticket.dependencies.includes(id)}
                                      onChange={(e) =>
                                        change(i, {
                                          dependencies: e.target.checked
                                            ? [...ticket.dependencies, id]
                                            : ticket.dependencies.filter(
                                                (d) => d !== id,
                                              ),
                                        })
                                      }
                                    />
                                    {id}
                                  </label>
                                ))}
                            </fieldset>
                          )}
                        </>
                      ) : (
                        <>
                          <h3>{ticket.description}</h3>
                          {view.updates?.[i] && (
                            <p>
                              <mark>
                                {view.updates[i].description.slice(
                                  ticket.description.length,
                                )}
                              </mark>
                            </p>
                          )}
                          <small>Acceptance checks</small>
                          <ul>
                            {ticket.acceptance_criteria.map((criterion, j) => (
                              <li key={j}>{criterion}</li>
                            ))}
                            {view.updates?.[i]?.acceptance_criteria
                              .slice(ticket.acceptance_criteria.length)
                              .map((text) => (
                                <li key={text}>
                                  <mark>{text}</mark>
                                </li>
                              ))}
                          </ul>
                          <p>
                            Depends on{" "}
                            {ticket.dependencies.join(", ") ||
                              "no other tickets"}
                          </p>
                        </>
                      )}
                    </article>
                  );
                })}
                {view.updates ? (
                  <button className="primary" onClick={() => act("sync")}>
                    {pending === "sync"
                      ? "Syncing…"
                      : "Approve changes and sync GitHub"}
                  </button>
                ) : editing ? (
                  <div className="actions">
                    <button onClick={() => edit(null)}>Cancel</button>
                    <button
                      className="primary"
                      disabled={
                        JSON.stringify(editing) === JSON.stringify(editable) ||
                        editing.some(
                          (t) =>
                            !t.description.trim() ||
                            t.acceptance_criteria.some((c) => !c.trim()),
                        )
                      }
                      onClick={() => act("edit", { tickets: editing })}
                    >
                      Save new revision
                    </button>
                  </div>
                ) : (
                  <>
                    <div className="actions">
                      {(!view.architecture || status === "draft") && (
                        <button
                          disabled={
                            !tickets.length ||
                            view.complete ||
                            view.design_blocked ||
                            publicationBusy ||
                            view.redesign_only
                          }
                          onClick={() => {
                            confirm(false);
                            edit(editable);
                          }}
                        >
                          Edit tickets
                        </button>
                      )}
                      {status === "draft" && (
                        <button
                          className="refuse"
                          onClick={() => act("refuse")}
                        >
                          Refuse revision
                        </button>
                      )}
                    </div>
                    {status === "draft" && (
                      <>
                        <label className="tick">
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={(e) => confirm(e.target.checked)}
                          />
                          I reviewed all tickets
                          {view.architecture ? ", files and checks" : ""} in
                          revision {revision}.
                        </label>
                        <button
                          className="primary"
                          disabled={!checked || !tickets.length}
                          onClick={() => act("approve")}
                        >
                          Approve entire revision {revision}
                        </button>
                      </>
                    )}
                  </>
                )}
              </fieldset>
            </>
          )}
          <small className="gate">
            {view.complete ? (
              <>
                <Check />
                All tickets merged
              </>
            ) : ready ? (
              <>
                <Check />
                Revision ready for execution
              </>
            ) : (
              <>
                <Lock />
                Execution locked until the whole plan is approved and published.
              </>
            )}
          </small>
        </section>
      </div>
    </>
  );
}
