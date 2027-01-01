import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import WorkerLimits from "./WorkerLimits";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function open(busy = false) {
  const view = {
    requests: 8,
    tools: 24,
    seconds: 98,
    request_limit: 8,
    tool_limit: 48,
    seconds_limit: 900,
    version: "v1",
    busy,
    budget_stop: true,
    spending_available: true,
    ticket: null,
    revision: 3,
  };
  const writes: RequestInit[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    if (url === "/api/v1/projects/3/worker-limits/reset") {
      writes.push(init);
      view.requests = view.tools = view.seconds = 0;
      view.version = "reset";
      return Response.json(view);
    }
    expect(url).toBe("/api/v1/projects/3/worker-limits");
    if (init.method === "PUT") {
      writes.push(init);
      const change = JSON.parse(String(init.body));
      view.request_limit = change.request_limit;
      view.version = "v2";
      view.budget_stop = !change.resume;
    }
    return Response.json(view);
  });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <WorkerLimits project={3} csrf="owner" expire={vi.fn()} />
    </QueryClientProvider>,
  );
  return { view, writes, user: userEvent.setup() };
}

it("preserves usage and requires explicit confirmation to resume", async () => {
  const { writes, user } = open();
  const confirm = vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true);
  vi.stubGlobal("confirm", confirm);
  const input = await screen.findByLabelText("AI requests");
  expect(screen.getByText(/8 of 8 used/)).toBeVisible();
  await user.click(screen.getByText("Save and resume"));
  expect(screen.getByRole("alert")).toHaveTextContent("Increase");
  expect(writes).toHaveLength(0);
  await user.clear(input);
  await user.type(input, "20");
  await user.click(screen.getByText("Save limits"));
  await screen.findByText(/Execution remains paused/);
  expect(JSON.parse(String(writes[0].body))).toEqual({
    request_limit: 20,
    tool_limit: 48,
    seconds_limit: 900,
    resume: false,
    version: "v1",
  });
  await screen.findByText("8 of 20 used");
  await user.click(screen.getByText("Save and resume"));
  expect(writes).toHaveLength(1);
  await user.click(screen.getByText("Save and resume"));
  await screen.findByText(/Worker resumed/);
  expect(writes[1].headers).toMatchObject({ "X-CSRF-Token": "owner" });
  expect(JSON.parse(String(writes[1].body))).toMatchObject({
    resume: true,
    version: "v2",
  });
});
it("locks changes while the worker is busy", async () => {
  open(true);
  expect(await screen.findByLabelText("Tool calls")).toBeDisabled();
  expect(screen.getByText("Save and resume")).toBeDisabled();
  expect(screen.getByText("Reset usage")).toBeDisabled();
});
it("refreshes counters, confirms unchanged usage and retries failed reads without saving", async () => {
  const { view, writes, user } = open();
  await screen.findByText(/8 of 8 used/);
  const refresh = () => user.click(screen.getByText("Refresh usage"));
  await refresh();
  await screen.findByText("Usage refreshed. No changes.");
  view.tools = 30;
  view.version = "v2";
  await refresh();
  await screen.findByText("30 of 48 used");
  const original = globalThis.fetch;
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(new Response(null, { status: 500 })),
  );
  await refresh();
  await screen.findByText("Could not load worker usage.");
  vi.stubGlobal("fetch", original);
  await refresh();
  await screen.findByText("30 of 48 used");
  expect(writes).toHaveLength(0);
});
it("resets only counters after confirmation without saving or resuming", async () => {
  const { writes, user } = open();
  vi.stubGlobal(
    "confirm",
    vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true),
  );
  const button = await screen.findByText("Reset usage");
  await user.click(button);
  expect(writes).toHaveLength(0);
  await user.click(button);
  await screen.findByText("0 of 8 used");
  expect(screen.getByText("0 of 48 used")).toBeVisible();
  expect(screen.getByText("0 of 900 used")).toBeVisible();
  expect(screen.getByText("Reset usage")).toBeDisabled();
  expect(writes).toHaveLength(1);
  expect(writes[0]).toMatchObject({
    method: "POST",
    headers: { "X-CSRF-Token": "owner" },
    body: JSON.stringify({ version: "v1" }),
  });
});
