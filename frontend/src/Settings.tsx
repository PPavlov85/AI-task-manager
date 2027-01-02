import { modelResults, testModels } from "./modelChecks";
import { useState, useEffect, useRef, type FormEvent } from "react";
import {
  Check,
  GitBranch,
  Layers3,
  SlidersHorizontal,
  ShieldCheck,
} from "lucide-react";
import { api, Failure, problem, type Schema } from "./api";
const roles = ["manager", "architect", "developer", "qa"] as const;
const models = [
  "openai/gpt-4o-mini",
  "anthropic/claude-3.5-haiku",
  "google/gemini-2.5-flash-lite",
  "deepseek/deepseek-chat",
];
type Project = Schema["Project"];
type Props = {
  project?: Project;
  csrf: string;
  expire: () => void;
  deleted: (id: number) => void;
  saved: (p: Project) => void;
};
function explain(gap: string) {
  if (gap === "required_checks_missing")
    return "Configure required checks on the target branch.";
  if (gap === "up_to_date_not_required")
    return "Require branches to be up to date before merging.";
  if (gap.startsWith("branch_policy") || gap === "admin_bypass_possible")
    return "Enable branch protection for administrators and grant access to inspect it.";
  if (gap === "force_pushes_allowed")
    return "Disable force pushes on the target branch.";
  if (gap === "issues_disabled") return "Enable GitHub Issues.";
  if (gap.includes("project"))
    return "Grant write access to this GitHub Project.";
  return "Check repository write access and branch protection.";
}
export default function Settings({
  project,
  csrf,
  expire,
  saved,
  deleted,
}: Props) {
  const gh = project?.github;
  const [repo, setRepo] = useState(gh ? gh.owner + "/" + gh.repository : "");
  const [type, setType] = useState<"user" | "organization">(
    gh?.owner_type ?? "user",
  );
  const [branch, setBranch] = useState(project?.target_branch ?? "develop");
  const [board, setBoard] = useState(gh?.project_number.toString() ?? "");
  const [budget, setBudget] = useState(
    ((project?.spending_cents ?? 0) / 100).toFixed(2),
  );
  const [choices, setChoices] = useState<Schema["Models"]>({
    manager: project?.models.manager ?? models[0],
    architect: project?.models.architect ?? models[2],
    developer: project?.models.developer ?? models[0],
    qa: project?.models.qa ?? models[2],
  });
  const [generation, setGeneration] = useState<Schema["GenerationSettings"]>(
    project?.generation ?? {
      manager: { max_tokens: 2048, effort: "auto" },
      architect: { max_tokens: 16384, effort: "auto" },
      developer: { max_tokens: 12288, effort: "auto" },
      qa: { max_tokens: 4096, effort: "low" },
      retry_qa: true,
    },
  );
  const [results, setResults] = useState<Record<string, string>>({});
  const [testing, setTesting] = useState(false);
  async function checkChoices() {
    setTesting(true);
    setResults({});
    try {
      const invalid = roles.filter(
        (role) =>
          !/^[a-zA-Z0-9][a-zA-Z0-9._-]*\/[a-zA-Z0-9][a-zA-Z0-9._-]*(:[a-zA-Z0-9_-]+)?$/.test(
            choices[role],
          ) || choices[role].length > 160,
      );
      if (invalid.length) {
        setResults(
          Object.fromEntries(invalid.map((role) => [role, "invalid"])),
        );
        return;
      }
      setResults(await testModels(choices, csrf));
    } catch (err) {
      if (err instanceof Failure && err.status === 401) return expire();
      setResults({ error: problem(err) });
    } finally {
      setTesting(false);
    }
  }
  const [auto, setAuto] = useState(project?.merge_mode === "automatic");
  const [verified, setVerified] = useState<Schema["Verified"]>();
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [done, setDone] = useState(false);
  const last = useRef({ payload: "", key: "" });
  const [deleteError, setDeleteError] = useState("");
  async function remove() {
    if (!project) return;
    const name = gh
      ? gh.owner + "/" + gh.repository
      : "repository " + project.repository_id;
    if (
      !window.confirm(
        "Delete " +
          name +
          " from AI Task Manager? This permanently removes local chat, plans, tickets and run history. GitHub and files on disk will be unchanged.",
      )
    )
      return;
    setBusy(true);
    setDeleteError("");
    try {
      await api(
        "projects/" + project.id + "?expected_version=" + project.version,
        {
          method: "DELETE",
          headers: { "X-CSRF-Token": csrf },
        },
      );
      deleted(project.id);
    } catch (err) {
      if (err instanceof Failure && err.status === 401) return expire();
      setDeleteError(
        err instanceof Failure && err.status === 409
          ? "Project changed or work is pending. Refresh Settings and check Execution before deleting."
          : "Could not delete the project. Refresh and try again.",
      );
    } finally {
      setBusy(false);
    }
  }
  function clear() {
    setVerified(undefined);
    setError("");
    setAuto(false);
  }
  useEffect(() => {
    if (!verified) return;
    const timeout = setTimeout(() => {
      setVerified(undefined);
      setError("GitHub verification expired. Verify access again.");
    }, 300000);
    return () => clearTimeout(timeout);
  }, [verified]);
  const alertRef = useRef<HTMLParagraphElement>(null);
  const [submission, setSubmission] = useState(0);
  useEffect(() => {
    if (error) alertRef.current?.focus();
  }, [error, submission]);
  const eligible = verified?.gaps.length === 0;
  async function send(save: boolean) {
    setSubmission((count) => count + 1);
    setError("");
    setDone(false);
    if (!/^[a-zA-Z0-9][a-zA-Z0-9-]*\/[\w.-]+$/.test(repo))
      return setError("Enter a repository as owner/repository.");
    if (
      !/^[\w][\w./-]*$/.test(branch) ||
      branch.includes("..") ||
      branch.endsWith("/")
    )
      return setError("Enter a valid target branch.");
    if (!/^[1-9]\d*$/.test(board))
      return setError("Enter the Project number from the board URL.");
    const [owner, repository] = repo.split("/");
    const github = {
      owner,
      repository,
      owner_type: type,
      project_number: Number(board),
    };
    const headers = {
      "Content-Type": "application/json",
      "X-CSRF-Token": csrf,
    };
    setBusy(true);
    try {
      if (!save) {
        const result = await api<Schema["Verified"]>("preflight", {
          method: "POST",
          headers,
          body: JSON.stringify({
            github,
            target_branch: branch,
          } satisfies Schema["Lookup"]),
        });
        if (project && result.repository_id !== project.repository_id)
          return setError("This repository does not match the saved project.");
        setVerified(result);
        if (result.gaps.length) setAuto(false);
        return;
      }
      if (!verified) return setError("Verify GitHub access before saving.");
      if (!/^\d+(\.\d{1,2})?$/.test(budget) || Number(budget) > 21474836.47)
        return setError(
          "Enter a nonnegative spending threshold with up to two decimal places.",
        );
      if (
        Object.values(choices).some((m) => !/^([\w.-]+)\/([\w.:-]+)$/.test(m))
      )
        return setError("Use provider/model for each model ID.");
      if (
        roles.some(
          (role) =>
            !Number.isInteger(generation[role].max_tokens) ||
            generation[role].max_tokens < 256 ||
            generation[role].max_tokens > 65536,
        )
      )
        return setError(
          "Enter a whole number from 256 to 65,536 for each role’s maximum output tokens.",
        );
      const settings: Schema["SettingsCommand"] = {
        github,
        board_id: verified.board_id,
        target_branch: branch,
        models: choices,
        generation,
        merge_mode: auto && eligible ? "automatic" : "manual",
        expected_version: project?.version ?? 0,
        spending_cents: Math.round(Number(budget) * 100),
      };
      const payload = JSON.stringify(
        project
          ? settings
          : ({
              ...settings,
              repository_id: verified.repository_id,
            } satisfies Schema["Registration"]),
      );
      if (last.current.payload !== payload)
        last.current = { payload, key: crypto.randomUUID() };
      const result = await api<Project>(
        project ? "projects/" + project.id : "projects",
        {
          method: project ? "PUT" : "POST",
          headers: { ...headers, "Idempotency-Key": last.current.key },
          body: payload,
        },
      );
      setDone(true);
      saved(result);
    } catch (err) {
      if (err instanceof Failure && err.status === 401) {
        expire();
        return;
      }
      setError(problem(err));
      if (!save) setVerified(undefined);
    } finally {
      setBusy(false);
    }
  }
  return (
    <main className="settings">
      <div className="eyebrow">Project settings</div>
      <h1>{project ? "Edit project" : "New project"}</h1>
      <p>
        {project
          ? "Update the repository connection and agent settings."
          : "Connect a GitHub repository and choose how your team works."}
      </p>
      {error && (
        <p role="alert" ref={alertRef} tabIndex={-1}>
          {error}
        </p>
      )}
      <form
        onChange={() => setDone(false)}
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          void send(true);
        }}
        noValidate
      >
        <fieldset disabled={busy || testing}>
          <section>
            <h2>
              <GitBranch />
              GitHub connection
            </h2>
            <div className="grid" onChange={clear}>
              <label>
                Repository
                <input
                  value={repo}
                  onChange={(e) => setRepo(e.target.value)}
                  placeholder="owner/repository"
                />
              </label>
              <label>
                Owner type
                <select
                  value={type}
                  onChange={(e) =>
                    setType(e.target.value === "user" ? "user" : "organization")
                  }
                >
                  <option value="user">Personal account</option>
                  <option value="organization">Organization</option>
                </select>
              </label>
              <label>
                Target branch
                <input
                  value={branch}
                  onChange={(e) => setBranch(e.target.value)}
                />
              </label>
              <label>
                Project board number
                <input
                  inputMode="numeric"
                  placeholder="e.g. 3"
                  value={board}
                  onChange={(e) => setBoard(e.target.value)}
                />
              </label>
            </div>
            <div className="verify">
              <button type="button" onClick={() => void send(false)}>
                <ShieldCheck /> Verify access
              </button>
              {verified ? (
                <small>
                  <Check />
                  Board connected
                </small>
              ) : (
                <small>Read-only GitHub check</small>
              )}
            </div>
            {verified?.gaps.length ? (
              <p className="warning">
                {[...new Set(verified.gaps.map(explain))].join(" ")}
              </p>
            ) : null}
          </section>
          <section>
            <h2>
              <Layers3 />
              Agent models
            </h2>
            <p className="modelHint">
              Maximum output tokens apply to each request, including reasoning
              tokens. Auto uses the provider’s default reasoning effort.
            </p>
            <div className="roleSettings">
              {roles.map((role) => {
                const title =
                  role === "qa" ? "QA" : role[0].toUpperCase() + role.slice(1);
                const options = generation[role];
                return (
                  <div key={role} className="roleFields">
                    <label>
                      {title}
                      <input
                        list="models"
                        value={choices[role]}
                        onChange={(e) => {
                          setResults({});
                          setChoices({ ...choices, [role]: e.target.value });
                        }}
                      />
                    </label>
                    <label>
                      Max output tokens
                      <input
                        type="number"
                        aria-label={title + " max output tokens"}
                        min={256}
                        max={65536}
                        step={1}
                        value={options.max_tokens || ""}
                        onChange={(e) =>
                          setGeneration({
                            ...generation,
                            [role]: {
                              ...options,
                              max_tokens: Number(e.target.value),
                            },
                          })
                        }
                      />
                    </label>
                    <label>
                      Reasoning
                      <select
                        aria-label={title + " reasoning"}
                        value={options.effort}
                        onChange={(e) =>
                          setGeneration({
                            ...generation,
                            [role]: {
                              ...options,
                              effort: e.target
                                .value as Schema["RoleOptions"]["effort"],
                            },
                          })
                        }
                      >
                        <option value="auto">Auto</option>
                        <option value="low">Low</option>
                        <option value="medium">Medium</option>
                        <option value="high">High</option>
                      </select>
                    </label>
                    {results[role] && (
                      <small
                        role="status"
                        style={{
                          color:
                            results[role] === "available"
                              ? "#087553"
                              : "#b42318",
                        }}
                      >
                        {results[role] === "invalid"
                          ? "Enter a valid provider/model ID."
                          : modelResults[results[role]]}
                      </small>
                    )}
                  </div>
                );
              })}
            </div>
            <label className="qaRetry">
              <input
                type="checkbox"
                checked={generation.retry_qa}
                onChange={(e) =>
                  setGeneration({ ...generation, retry_qa: e.target.checked })
                }
              />
              Retry incomplete QA replies once
            </label>
            <p className="modelHint">
              A retry can incur a second charge. It runs only after the first
              cost is recorded and spending is checked again.
            </p>
            <datalist id="models">
              {models.map((m) => (
                <option value={m} key={m} />
              ))}
            </datalist>
            <div className="verify">
              <button type="button" onClick={checkChoices}>
                {testing ? "Testing…" : "Test models"}
              </button>
              <small>
                Checks OpenRouter availability and capabilities for these IDs
                without a paid request.
              </small>
            </div>
            {results.error && <p role="alert">{results.error}</p>}
          </section>
          <section>
            <h2>
              <SlidersHorizontal />
              Execution controls
            </h2>
            <div className="grid">
              <label>
                Merge mode
                <select
                  value={auto ? "automatic" : "manual"}
                  onChange={(e) => setAuto(e.target.value === "automatic")}
                >
                  <option value="manual">Manual approval</option>
                  <option value="automatic" disabled={!eligible}>
                    Automatic
                  </option>
                </select>
              </label>
              <label>
                Spending threshold (USD)
                <input
                  inputMode="decimal"
                  value={budget}
                  onChange={(e) => setBudget(e.target.value)}
                />
              </label>
            </div>
            <small>
              {eligible
                ? "Automatic merge is eligible. GitHub checks run again before merge."
                : "Automatic merge requires verified branch protection and required checks."}{" "}
              A threshold of $0 allows no paid calls.
            </small>
          </section>
          {deleteError && <p role="alert">{deleteError}</p>}
          <footer>
            {project && (
              <button
                type="button"
                className="deleteProject"
                disabled={busy}
                onClick={remove}
              >
                Delete project
              </button>
            )}
            {done && <small role="status">Settings saved</small>}
            <button disabled={busy} className="primary">
              {busy ? "Working…" : project ? "Save settings" : "Create project"}
            </button>
          </footer>
        </fieldset>
      </form>
    </main>
  );
}
