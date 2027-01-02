import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import App from "./App";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
function mock(
  status = 200,
  detail: unknown = { repository_id: 17, board_id: "PVT_test", gaps: [] },
) {
  let registered: unknown;
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith("/session")) return Response.json({ csrf: "csrf" });
    if (url.endsWith("/preflight")) return Response.json(detail, { status });
    if (url.endsWith("/planning"))
      return Response.json({ turns: [], tickets: [], version: 1 });
    if (init.method === "DELETE") registered = undefined;
    if (init.method === "POST") {
      registered = {
        ...JSON.parse(String(init.body)),
        id: 1,
        version: 1,
      };
      return Response.json(registered);
    }
    return Response.json(registered ? [registered] : []);
  });
  vi.stubGlobal("fetch", fetcher);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <App />
    </QueryClientProvider>,
  );
  return fetcher;
}
async function connect() {
  const user = userEvent.setup();
  await user.type(await screen.findByLabelText("Repository"), "octo/demo");
  await user.type(screen.getByLabelText("Project board number"), "3");
  await user.click(screen.getByText("Verify access"));
  return user;
}
it("rejects invalid settings before sending a write", async () => {
  const fetcher = mock();
  const user = userEvent.setup();
  await user.click(await screen.findByText("Create project"));
  expect(screen.getByRole("alert")).toHaveTextContent("owner/repository");
  expect(screen.getByRole("alert")).toHaveFocus();
  expect(fetcher).toHaveBeenCalledTimes(2);
  await user.type(screen.getByLabelText("Repository"), "octo/demo");
  await user.type(screen.getByLabelText("Project board number"), "3");
  await user.click(screen.getByText("Verify access"));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(fetcher.mock.calls.at(-1)?.[0]).toMatch(/preflight$/);
});
it("reports an unavailable board without showing server details", async () => {
  mock(422, { detail: "project_missing_or_inaccessible" });
  await connect();
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Board unavailable",
  );
  expect(screen.getByRole("option", { name: "Automatic" })).toBeDisabled();
});
it("returns to owner login on expiry", async () => {
  mock(401, { detail: "private-marker" });
  await connect();
  expect(await screen.findByLabelText("Owner token")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("Session expired");
  expect(screen.queryByText("private-marker")).toBeNull();
});
it("requires a fresh eligible result for automatic mode", async () => {
  mock(200, {
    repository_id: 17,
    board_id: "PVT_test",
    gaps: ["required_checks_missing"],
  });
  await connect();
  expect(
    await screen.findByText(/Configure required checks/),
  ).toBeInTheDocument();
  expect(screen.getByRole("option", { name: "Automatic" })).toBeDisabled();
});
it("clears automatic mode on a branch change", async () => {
  mock();
  const user = await connect();
  await user.selectOptions(screen.getByLabelText("Merge mode"), "automatic");
  await user.type(screen.getByLabelText("Target branch"), "2");
  expect(screen.getByLabelText("Merge mode")).toHaveValue("manual");
  expect(screen.getByRole("option", { name: "Automatic" })).toBeDisabled();
});
it("registers manual settings with four models, cents and CSRF", async () => {
  const fetcher = mock();
  const user = await connect();
  const qaTokens = screen.getByLabelText("QA max output tokens");
  expect(qaTokens).toHaveValue(4096);
  await user.clear(qaTokens);
  await user.type(qaTokens, "3072");
  await user.selectOptions(
    screen.getByLabelText("Architect reasoning"),
    "medium",
  );
  await user.click(screen.getByLabelText("Retry incomplete QA replies once"));
  const amount = screen.getByLabelText("Spending threshold (USD)");
  await user.clear(amount);
  await user.type(amount, "-1");
  await user.click(screen.getByText("Create project"));
  expect(screen.getByRole("alert")).toHaveTextContent("nonnegative");
  await user.clear(amount);
  await user.type(amount, "0.10");
  await user.click(screen.getByText("Create project"));
  expect(
    await screen.findByRole("heading", { name: "octo/demo" }),
  ).toBeInTheDocument();
  expect(screen.getByText("Manager & plan")).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  const req = fetcher.mock.calls.find(
    ([url, init]) => url.endsWith("/projects") && init.method === "POST",
  )![1];
  expect(req.headers).toMatchObject({
    "X-CSRF-Token": "csrf",
    "Idempotency-Key": expect.any(String),
  });
  const body = JSON.parse(String(req.body));
  expect(body).toMatchObject({
    spending_cents: 10,
    repository_id: 17,
    board_id: "PVT_test",
    merge_mode: "manual",
    expected_version: 0,
  });
  expect(body.generation).toMatchObject({
    qa: { max_tokens: 3072, effort: "low" },
    architect: { max_tokens: 16384, effort: "medium" },
    retry_qa: false,
  });
  expect(Object.keys(body.models)).toEqual([
    "manager",
    "architect",
    "developer",
    "qa",
  ]);
});
it("deletes only after confirmation and returns to new project", async () => {
  const fetcher = mock();
  const user = await connect();
  expect(screen.queryByText("Delete project")).toBeNull();
  await user.click(screen.getByText("Create project"));
  await user.click(await screen.findByText("Settings"));
  const button = await screen.findByText("Delete project");
  vi.stubGlobal(
    "confirm",
    vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true),
  );
  await user.click(button);
  expect(fetcher.mock.calls.some(([, init]) => init.method === "DELETE")).toBe(
    false,
  );
  await user.click(button);
  expect(await screen.findByText("Create project")).toBeInTheDocument();
  expect(fetcher).toHaveBeenCalledWith(
    "/api/v1/projects/1?expected_version=1",
    expect.objectContaining({
      method: "DELETE",
      headers: { "X-CSRF-Token": "csrf" },
    }),
  );
});
it("checks models before project creation and clears stale results", async () => {
  const send = mock();
  const user = userEvent.setup();
  const button = await screen.findByText("Test models");
  send.mockResolvedValueOnce(
    Response.json({ qa: "unavailable", manager: "available" }),
  );
  await user.click(button);
  expect(await screen.findByText(/Unavailable for this key/)).toBeVisible();
  expect(send.mock.calls.at(-1)?.[0]).toBe("/api/v1/models/test");
  await user.type(screen.getAllByDisplayValue("openai/gpt-4o-mini")[0], "x");
  expect(screen.queryByText(/Unavailable for this key/)).toBeNull();
});
it("keeps the unsent Manager draft on tab switches until manually cleared", async () => {
  mock();
  const user = await connect();
  await user.click(screen.getByText("Create project"));
  const field = () => screen.findByLabelText("Message Manager");
  await user.type(await field(), "Add subtraction");
  const switchTabs = async () => {
    await user.click(screen.getByText("Settings"));
    await user.click(screen.getByText("Manager & plan"));
  };
  await switchTabs();
  expect(await field()).toHaveValue("Add subtraction");
  await user.clear(await field());
  await switchTabs();
  expect(await field()).toHaveValue("");
});
