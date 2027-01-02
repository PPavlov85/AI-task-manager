import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import Monitor from "./Monitor";
import type { Schema } from "./api";
import { act, fireEvent, waitFor } from "@testing-library/react";
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
const github = {
  owner: "octo",
  repository: "demo",
  owner_type: "user",
  project_number: 3,
} as const;
const project: Schema["Project"] = {
  id: 1,
  version: 1,
  repository_id: 17,
  board_id: "PVT_demo",
  models: {},
  target_branch: "develop",
  merge_mode: "manual",
  spending_cents: 0,
  github,
};
const head = "a".repeat(40);
const run = {
  id: 7,
  ticket: "A",
  version: 5,
  state: "awaiting_merge",
  issue: 1,
  pr: 2,
  attempt: 2,
  head,
  approved: false,
  active: true,
  checks: [{ name: "python.syntax", outcome: "passed" }],
  qa: "accept",
};
const snapshot = {
  run,
  known: "0.031",
  unknown: 1,
  timeline: [
    {
      sequence: 9,
      time: "2026-01-01",
      kind: "job",
      job_id: "run-7",
      state: "awaiting_merge",
    },
  ],
};
function setup(response: unknown = snapshot) {
  class Stream extends EventTarget {
    onopen = () => {};
    onerror = () => {};
    close() {}
  }
  const stream = new Stream();
  vi.stubGlobal(
    "EventSource",
    class {
      constructor() {
        return stream;
      }
    },
  );
  const fetch = vi.fn(async (_url: string, _init: RequestInit) =>
    Response.json(response),
  );
  vi.stubGlobal("fetch", fetch);
  render(<Monitor project={project} csrf="test" expire={vi.fn()} />);
  act(() => stream.onopen());
  return { stream, fetch };
}
it("keeps actions disabled through reconnect and ignores replayed events", async () => {
  const { stream, fetch } = setup();
  const pause = await screen.findByText("Pause");
  expect(screen.getByText(/1 unpriced/)).toBeVisible();
  expect(screen.getByText("Issue #1")).toHaveAttribute(
    "href",
    "https://github.com/octo/demo/issues/1",
  );
  act(() => stream.onerror());
  expect(pause).toBeDisabled();
  let finish!: (r: Response) => void;
  fetch.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  act(() => stream.onopen());
  expect(pause).toBeDisabled();
  finish(Response.json(snapshot));
  await waitFor(() => expect(pause).toBeEnabled());
  stream.dispatchEvent(new MessageEvent("job", { lastEventId: "9" }));
  expect(screen.getAllByText(/run-7/)).toHaveLength(1);
  expect(fetch).toHaveBeenCalledTimes(3);
});
it("approves only the displayed SHA once and blocks a changed head", async () => {
  const { fetch } = setup();
  const merge = await screen.findByText(/Merge displayed/);
  expect(screen.getByText("Pending owner approval")).toBeVisible();
  let finish!: (r: Response) => void;
  fetch
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    )
    .mockResolvedValueOnce(
      Response.json({
        ...snapshot,
        run: { ...run, state: "blocked", reason: "drift", expired: true },
      }),
    );
  fireEvent.click(merge);
  fireEvent.click(merge);
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(JSON.parse(String(fetch.mock.calls[1][1].body))).toEqual({
    action: "merge",
    head,
    expected_version: 5,
  });
  finish(Response.json({ accepted: true }));
  expect(await screen.findByText(/Evidence expired/)).toBeVisible();
  expect(screen.queryByText(/Merge displayed/)).toBeNull();
});
it("stops after the directed repair without offering another attempt", async () => {
  const { fetch } = setup();
  await screen.findByText("Pause");
  fetch.mockResolvedValueOnce(Response.json({})).mockResolvedValueOnce(
    Response.json({
      ...snapshot,
      run: {
        ...run,
        state: "blocked",
        reason: "correction_exhausted",
        attempt: 5,
        remaining_corrections: 0,
        qa: "reject",
      },
    }),
  );
  await userEvent.click(screen.getByText("Pause"));
  expect(await screen.findByText(/directed repair did not pass/)).toBeVisible();
  expect(screen.getByText("Record decision to keep on hold")).toBeEnabled();
  expect(screen.queryByText("Reverify restored commit")).toBeNull();
  expect(screen.queryByText("Resolve and resume")).toBeNull();
});

it("keeps resume disabled for a pending reconciliation and displays owner decisions", async () => {
  const { fetch } = setup();
  await screen.findByText("Pause");
  fetch.mockResolvedValueOnce(Response.json({})).mockResolvedValueOnce(
    Response.json({
      ...snapshot,
      run: {
        ...run,
        state: "paused",
        resumable: true,
        recovery_hold: true,
        history: [{ decision: "hold", time: "2026-01-02", version: 5 }],
      },
    }),
  );
  await userEvent.click(screen.getByText("Pause"));
  expect(await screen.findByText("Resolve and resume")).toBeDisabled();
  expect(screen.getByText(/hold · version 5/)).toBeVisible();
});

it("explains the paid retry after an unchanged response without automatically resuming", async () => {
  const { fetch } = setup();
  await screen.findByText("Pause");
  fetch.mockResolvedValueOnce(Response.json({})).mockResolvedValueOnce(
    Response.json({
      ...snapshot,
      run: {
        ...run,
        state: "paused",
        reason: "no_changes",
        resumable: true,
        head: null,
      },
    }),
  );
  await userEvent.click(screen.getByText("Pause"));
  expect(
    await screen.findByText(/returned the file unchanged/),
  ).toHaveTextContent(/review unmet criteria.*incur a charge/);
  expect(screen.getByText("Resolve and resume")).toBeEnabled();
  expect(fetch).toHaveBeenCalledTimes(3);
});

it("shows an earlier failed check separately when the correction produces no commit", async () => {
  const { fetch } = setup();
  await screen.findByText("Pause");
  fetch.mockResolvedValueOnce(Response.json({})).mockResolvedValueOnce(
    Response.json({
      ...snapshot,
      run: {
        ...run,
        state: "paused",
        reason: "no_changes",
        head: null,
        checks: [],
        qa: null,
        previous: {
          attempt: 1,
          head,
          checks: [
            {
              name: "calculator.integration",
              outcome: "failed",
              detail: "GET / must serve index.html.",
            },
          ],
        },
      },
    }),
  );
  await userEvent.click(screen.getByText("Pause"));
  expect(
    await screen.findByText(/Previous candidate · Attempt 1/),
  ).toBeVisible();
  expect(screen.getByText(head)).toBeVisible();
  expect(screen.getByText(/calculator.integration · failed/)).toBeVisible();
  expect(screen.getByText("GET / must serve index.html.")).toBeVisible();
  expect(screen.getByText("No current checks")).toBeVisible();
  expect(screen.getByRole("alert")).toHaveTextContent(
    "Design remaining tickets",
  );
  expect(screen.queryByText(/Merge displayed/)).toBeNull();
});

it.each([
  ["developer_path", "outside the approved edits"],
  ["developer_format", "incorrectly formatted"],
  ["developer_filtered", "possible credentials"],
  ["developer_commit", "partial changes"],
  ["infrastructure", "No candidate was saved"],
])("explains a post-response pause for %s", async (reason, explanation) => {
  const { fetch } = setup();
  await screen.findByText("Pause");
  fetch.mockResolvedValueOnce(Response.json({})).mockResolvedValueOnce(
    Response.json({
      ...snapshot,
      run: {
        ...run,
        state: "paused",
        developer_replied: true,
        reason,
        head: null,
        checks: [],
        qa: null,
        resumable: true,
      },
    }),
  );
  await userEvent.click(screen.getByText("Pause"));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent(explanation);
  expect(alert).toHaveTextContent("incur a charge");
  expect(alert).not.toHaveTextContent("Check worker connectivity");
  expect(fetch).toHaveBeenCalledTimes(3);
});

it("offers the remaining correction budget only on explicit continuation of a legacy run", async () => {
  const { fetch } = setup();
  await screen.findByText("Pause");
  fetch.mockResolvedValueOnce(Response.json({})).mockResolvedValueOnce(
    Response.json({
      ...snapshot,
      run: {
        ...run,
        state: "blocked",
        reason: "correction_exhausted",
        pr: null,
        remaining_corrections: 2,
      },
    }),
  );
  await userEvent.click(screen.getByText("Pause"));
  const button = await screen.findByText("Continue automatic corrections");
  expect(fetch).toHaveBeenCalledTimes(3);
  expect(screen.getByRole("alert")).toHaveTextContent("2 corrections remain");
  await userEvent.click(button);
  expect(JSON.parse(String(fetch.mock.calls[3][1].body))).toEqual({
    action: "resolve",
    head,
    expected_version: 5,
  });
});
it("distinguishes partial totals from zero and shows role usage", async () => {
  const totals = {
    role: null,
    calls: 2,
    input_tokens: 120,
    output_tokens: 30,
    missing_tokens: 1,
    known_cost: "0.00012",
    missing_cost: 1,
  };
  setup({
    ...snapshot,
    run: null,
    completion: {
      revision: 1,
      branch: "develop",
      finished_at: "2026-01-01",
      tickets: [{ ticket_id: "A", description: "Add" }],
      totals,
      roles: [{ ...totals, role: "qa" }],
    },
  });
  expect(await screen.findByText("Known tokens")).toBeVisible();
  expect(screen.getByText("150", { selector: "dd" })).toBeVisible();
  expect(
    screen.getByText("Missing token counts for 1 of 2 calls."),
  ).toBeVisible();
  expect(screen.getByText("$0.00012")).toBeVisible();
  await userEvent.click(screen.getByText("Usage by role"));
  expect(screen.getByRole("rowheader", { name: "QA" })).toBeVisible();
});

it("resumes a funded budget pause with the displayed version", async () => {
  const { fetch } = setup({ ...snapshot, run: null, budget_version: "funded" });
  await userEvent.click(
    await screen.findByRole("button", { name: "Resume execution" }),
  );
  expect(fetch).toHaveBeenCalledWith(
    "/api/v1/projects/1/budget/resume",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ version: "funded" }),
    }),
  );
});
it("shows total active time, separate activity and a same-commit retry", async () => {
  const { fetch } = setup({
    ...snapshot,
    execution_seconds: 3671,
    executing: false,
    run: {
      ...run,
      pr: null,
      state: "blocked",
      attempt: 4,
      reason: "review_unavailable",
      description: "Start server — Use modules",
    },
  });
  expect(await screen.findByRole("timer")).toHaveTextContent("01:01:11");
  expect(screen.getByRole("list", { name: "Recent activity" })).toHaveAttribute(
    "tabindex",
    "0",
  );
  expect(screen.getByText("Use modules")).toBeVisible();
  await userEvent.click(screen.getByText("Recheck and resume"));
  expect(fetch).toHaveBeenCalledWith(
    "/api/v1/projects/1/runs/7/actions",
    expect.objectContaining({
      body: JSON.stringify({ action: "reverify", head, expected_version: 5 }),
    }),
  );
});

it("records a verified charge separately from resuming", async () => {
  vi.stubGlobal(
    "confirm",
    vi.fn(() => true),
  );
  const { fetch } = setup({
    ...snapshot,
    run: {
      ...run,
      state: "paused",
      reason: "uncertain",
      recovery_hold: true,
      resumable: true,
      pending_request: {
        role: "qa",
        model: "test/qa",
        invocation: 38,
        created: "2026-01-01",
        failure: "invalid_response",
      },
    },
  });
  await userEvent.type(
    await screen.findByLabelText("Verified charge (USD)"),
    "0.012345",
  );
  await userEvent.click(screen.getByText("Record verified charge"));
  expect(fetch).toHaveBeenCalledWith(
    "/api/v1/projects/1/runs/7/charge",
    expect.objectContaining({
      body: JSON.stringify({ invocation: 38, amount: "0.012345" }),
    }),
  );
  expect(fetch.mock.calls.some(([url]) => url.endsWith("/actions"))).toBe(
    false,
  );
});
