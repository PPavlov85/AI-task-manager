import { useState } from "react";
import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import Planning from "./Planning";
import type { Schema } from "./api";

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
const draft: Schema["PlanningView"] = {
  complete: false,
  design_blocked: false,
  redesign_only: false,
  discussion: false,
  needs_interface: false,
  github,
  version: 2,
  revision: 1,
  status: "draft",
  publication: null,
  ready: false,
  turns: [
    {
      owner: "Build a calculator",
      manager: {
        goal: "Plan the calculator",
        requirements: ["Add", "Document"],
      },
    },
  ],
  tickets: ["Add", "Document"].map((description, i) => ({
    ticket_id: "T" + (i + 1),
    description,
    acceptance_criteria: ["Verify " + description],
    dependencies: i ? ["T1"] : [],
    published: false,
    issue_number: null,
  })),
};
function open(view: Schema["PlanningView"] | null = draft) {
  const client = new QueryClient();
  const state = { view, code: 200 };
  const send = vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith("/planning"))
      return state.view
        ? Response.json(state.view)
        : Response.json({}, { status: 500 });
    return Response.json({}, { status: state.code });
  });
  vi.stubGlobal("fetch", send);
  function Editor() {
    const [message, setMessage] = useState("");
    return (
      <Planning
        project={project}
        csrf="csrf"
        expire={vi.fn()}
        message={message}
        setMessage={setMessage}
        sent={() => setMessage("")}
      />
    );
  }
  render(
    <QueryClientProvider client={client}>
      <Editor />
    </QueryClientProvider>,
  );
  return { state, send, user: userEvent.setup(), client };
}
it("recovers from a failed read and sends the first message by keyboard", async () => {
  const { state, send, user } = open(null);
  state.view = {
    ...draft,
    version: 1,
    tickets: [],
    turns: [],
    revision: null,
    status: null,
  };
  await user.click(await screen.findByText("Retry"));
  expect(await screen.findByText("No plan yet")).toBeVisible();
  await user.type(
    screen.getByLabelText("Message Manager"),
    "Build a calculator",
  );
  state.view = draft;
  await user.tab();
  await user.keyboard("{Enter}");
  expect(await screen.findByText("Plan the calculator")).toBeVisible();
  expect(screen.getByLabelText("Message Manager")).toHaveValue("");
  expect(send).toHaveBeenCalledWith(
    "/api/v1/projects/1/messages",
    expect.objectContaining({
      body: JSON.stringify({
        message: "Build a calculator",
        expected_version: 1,
      }),
    }),
  );
});
it("locks stale controls on a conflict and reloads the new revision", async () => {
  const { state, user } = open();
  await user.click(await screen.findByText("Edit tickets"));
  expect(screen.getByText("Save new revision")).toBeDisabled();
  await user.type(screen.getByLabelText("Description for T1"), " numbers");
  state.code = 409;
  await user.click(screen.getByText("Save new revision"));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "changed elsewhere",
  );
  expect(screen.getByText("Save new revision")).toBeDisabled();
  expect(screen.getByLabelText("Description for T1")).toHaveValue(
    "Add numbers",
  );
  state.view = { ...draft, revision: 2, version: 3 };
  await user.click(screen.getByText("Reload plan"));
  expect(await screen.findByText("Revision 2")).toBeVisible();
  expect(screen.getByText("Approve entire revision 2")).toBeDisabled();
});
it("invalidates a checked approval on concurrent edits", async () => {
  const { client, user } = open();
  await user.click(await screen.findByRole("checkbox"));
  client.setQueryData(["planning", 1], { ...draft, version: 3, revision: 2 });
  await screen.findByText("Reload plan");
  expect(screen.getByText("Approve entire revision 1")).toBeDisabled();
  expect(screen.getByText("Refuse revision")).toBeDisabled();
});
it("allows refusal and editing without approving the refused plan", async () => {
  const { state, user, send } = open();
  const refuse = await screen.findByText("Refuse revision");
  state.view = { ...draft, status: "refused", version: 3 };
  await user.click(refuse);
  await screen.findByText("refused");
  expect(screen.queryByText(/Approve entire/)).toBeNull();
  await user.click(screen.getByText("Edit tickets"));
  await user.click(screen.getByRole("button", { name: "Move T2 up" }));
  await user.click(screen.getByLabelText("T1"));
  state.view = { ...draft, version: 4, revision: 2 };
  await user.click(screen.getByText("Save new revision"));
  await screen.findByText("Revision 2");
  const edit = send.mock.calls.find(([, init]) => init.method === "PUT")!;
  expect(JSON.parse(String(edit[1].body))).toMatchObject({
    expected_version: 3,
    tickets: [{ ticket_id: "T2", dependencies: [] }, { ticket_id: "T1" }],
  });
});
it("requires whole-plan approval and waits for every mapping", async () => {
  const { state, user, send, client } = open();
  const approve = await screen.findByText("Approve entire revision 1");
  expect(approve).toBeDisabled();
  expect(screen.getByText("Depends on T1")).toBeVisible();
  await user.click(screen.getByRole("checkbox"));
  state.view = {
    ...draft,
    version: 3,
    status: "approved",
    publication: "paused",
    tickets: [
      { ...draft.tickets[0], issue_number: 23, published: true },
      draft.tickets[1],
    ],
  };
  await user.click(approve);
  await screen.findByText("1 of 2 published");
  expect(send).toHaveBeenCalledWith(
    "/api/v1/projects/1/plans/1/approve",
    expect.objectContaining({
      body: '{"expected_version":2}',
      headers: expect.objectContaining({
        "Idempotency-Key": expect.any(String),
        "X-CSRF-Token": "csrf",
      }),
    }),
  );
  expect(screen.getByText(/Execution locked/)).toBeVisible();
  expect(screen.getByText("#23")).toHaveAttribute(
    "href",
    "https://github.com/octo/demo/issues/23",
  );
  expect(screen.getByText("GitHub Project")).toHaveAttribute(
    "href",
    "https://github.com/users/octo/projects/3",
  );
  client.setQueryData(["planning", 1], {
    ...state.view,
    publication: "done",
    ready: true,
    tickets: state.view.tickets.map((t, i) => ({
      ...t,
      published: true,
      issue_number: 23 + i,
    })),
  });
  expect(await screen.findByText("Revision ready for execution")).toBeVisible();
  expect(screen.getByText("2 of 2 published")).toBeVisible();
});
it("sends discussion separately from a replacement plan", async () => {
  const { send, user } = open({ ...draft, discussion: true });
  await user.type(
    await screen.findByLabelText("Message Manager"),
    "What should we test?",
  );
  await user.click(screen.getByText("Discuss with Manager"));
  expect(send).toHaveBeenCalledWith(
    "/api/v1/projects/1/discussion",
    expect.objectContaining({ method: "POST" }),
  );
  expect(screen.getByText("Revision 1")).toBeVisible();
});
it("generates from saved turns with an empty composer", async () => {
  const { send, user } = open({
    ...draft,
    discussion: true,
    revision: null,
    tickets: [],
    status: null,
  });
  const generate = await screen.findByRole("button", {
    name: "Generate plan from conversation",
  });
  expect(generate).toHaveClass("primary");
  await user.click(generate);
  expect(send).toHaveBeenCalledWith(
    "/api/v1/projects/1/plans/generate",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ expected_version: 2 }),
    }),
  );
});
it("answers a setup question without starting execution", async () => {
  const { user, send } = open({
    ...draft,
    needs_interface: true,
    discussion: true,
  });
  await user.click(await screen.findByText(/Browser · HTML/));
  expect(send).toHaveBeenCalledWith(
    "/api/v1/projects/1/interface/browser",
    expect.objectContaining({ method: "POST" }),
  );
});

it("binds architecture, file permissions and checks to the plan review", async () => {
  const { user } = open({
    ...draft,
    discussion: true,
    architecture: {
      summary: "Built-in Node HTTP server",
      work: {
        T2: {
          operation: "create",
          path: "server.js",
          check: "calculator.api",
          instructions: "POST /api/sum",
        },
      },
    },
  });
  expect(await screen.findByText("Built-in Node HTTP server")).toBeVisible();
  expect(screen.getAllByText("server.js")).toHaveLength(2);
  expect(screen.getByText(/Required check · calculator.api/)).toBeVisible();
  expect(screen.getByText("Completed in an earlier revision")).toBeVisible();
  const button = screen.getByText("Approve entire revision 1");
  expect(button).toBeDisabled();
  await user.click(
    screen.getByLabelText(/I reviewed all tickets, files and checks/),
  );
  expect(button).toBeEnabled();
});

it("can design published tickets without regenerating requirements", async () => {
  vi.stubGlobal(
    "confirm",
    vi.fn(() => true),
  );
  const { user, send } = open({
    ...draft,
    discussion: true,
    status: "approved",
    ready: true,
    publication: "done",
    tickets: draft.tickets.map((t) => ({ ...t, published: true })),
  });
  await user.click(await screen.findByText("Design remaining tickets"));
  expect(send).toHaveBeenCalledWith(
    "/api/v1/projects/1/plans/generate",
    expect.objectContaining({
      body: JSON.stringify({ keep_tickets: true, expected_version: 2 }),
    }),
  );
});

it("distinguishes additional file changes from read-only dependency context", async () => {
  open({
    ...draft,
    architecture: {
      summary: "Integration",
      work: {
        T2: {
          operation: "edit",
          path: "client.py",
          check: "python.unittest",
          instructions: "Align the request",
          edit_files: ["server.py"],
          read_files: ["types.py"],
        },
      },
    },
  });
  expect(await screen.findByText("Also edit")).toHaveTextContent("server.py");
  expect(screen.getByText(/Read only/)).toHaveTextContent("types.py");
  expect(screen.getByText("Approve entire revision 1")).toBeDisabled();
});
it("locks completed work and allows new requirements after discussion", async () => {
  const view = {
    ...draft,
    discussion: true,
    status: "approved",
    ready: true,
    complete: true,
    publication: "done",
    tickets: draft.tickets.map((t) => ({ ...t, published: true })),
    turns: [{ owner: "Execution update", manager: "Finished" }],
  };
  const { client, user } = open(view);
  expect(await screen.findByText("Design remaining tickets")).toBeDisabled();
  expect(screen.getByText("Generate plan from conversation")).toBeDisabled();
  expect(screen.getByText("Edit tickets")).toBeDisabled();
  await user.type(screen.getByLabelText("Message Manager"), "Add subtraction");
  expect(screen.getByText("Discuss with Manager")).toBeEnabled();
  await user.clear(screen.getByLabelText("Message Manager"));
  client.setQueryData(["planning", 1], {
    ...view,
    turns: [...view.turns, { owner: "Add subtraction", manager: "OK" }],
  });
  await screen.findByText("OK");
  expect(screen.getByText("Generate plan from conversation")).toBeEnabled();
  expect(screen.getByText("Design remaining tickets")).toBeDisabled();
});
it("blocks generation during execution while keeping discussion available", async () => {
  open({ ...draft, discussion: true, design_blocked: true });
  expect(
    await screen.findByText("Generate plan from conversation"),
  ).toBeDisabled();
  expect(screen.getByLabelText("Message Manager")).toBeEnabled();
});
it("presents the proposed file layout and exact packages before approval", async () => {
  open({
    ...draft,
    architecture: {
      summary: "Nested app",
      work: {
        T1: {
          path: "app/package.json",
          operation: "create",
          check: "node.manifest",
          instructions: "Define packages",
          packages: ["react@19.2.0"],
        },
        T2: {
          path: "app/src/main.mjs",
          operation: "create",
          check: "node.syntax",
          instructions: "Implement app",
          read_files: ["app/package.json"],
        },
      },
    },
  });
  expect(await screen.findByText("Dependency · react@19.2.0")).toBeVisible();
  expect(screen.getByText(/Read only/)).toHaveTextContent("app/package.json");
  expect(screen.getByText(/Missing folders are created/)).toBeVisible();
  expect(screen.getByText("Approve entire revision 1")).toBeDisabled();
});

it("explains temporary package installation before approving a web build", async () => {
  open({
    ...draft,
    architecture: {
      summary: "React app",
      work: {
        T1: {
          path: "package.json",
          operation: "create",
          check: "web.install",
          instructions: "Define packages",
          packages: ["react@19.3.1"],
        },
        T2: {
          path: "src/main.tsx",
          operation: "create",
          check: "web.build",
          instructions: "Implement app",
          read_files: ["package.json"],
          packages: ["react@19.3.1"],
        },
      },
    },
  });
  expect(await screen.findByText("Isolated Docker build")).toBeVisible();
  expect(screen.getByText(/install scripts disabled/)).toBeVisible();
  expect(screen.getAllByText("Dependency · react@19.3.1")).toHaveLength(2);
  expect(screen.getByText("Approve entire revision 1")).toBeDisabled();
});

it("requires explicit consent to propose changes to approved requirements", async () => {
  vi.stubGlobal(
    "confirm",
    vi.fn(() => true),
  );
  const { user, send } = open({
    ...draft,
    discussion: true,
    status: "approved",
    ready: true,
    publication: "done",
  });
  const consent = await screen.findByLabelText(/Allow requirement changes/);
  expect(consent).not.toBeChecked();
  await user.click(consent);
  await user.click(screen.getByText("Generate plan from conversation"));
  expect(send).toHaveBeenCalledWith(
    "/api/v1/projects/1/plans/generate",
    expect.objectContaining({
      body: JSON.stringify({ revise_requirements: true, expected_version: 2 }),
    }),
  );
});

it.each([200, 503])(
  "shows a waiting message until generation settles with %i",
  async (status) => {
    const { send, user } = open({
      ...draft,
      discussion: true,
      revision: null,
      tickets: [],
      status: null,
    });
    const button = await screen.findByText("Generate plan from conversation");
    let finish!: (response: Response) => void;
    send.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          finish = resolve;
        }),
    );
    await user.click(button);
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Generating plan… Please wait.",
    );
    expect(button).toBeDisabled();
    finish(Response.json({ detail: "provider_timeout" }, { status }));
    expect(
      await screen.findByText("Generate plan from conversation"),
    ).toBeEnabled();
    expect(screen.queryByText(/Generating plan…/)).not.toBeInTheDocument();
  },
);
