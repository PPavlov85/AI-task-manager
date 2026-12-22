import type { components } from "./schema";
export type Schema = components["schemas"];
export class Failure extends Error {
  constructor(
    public status: number,
    code: string,
  ) {
    super(code);
  }
}
export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch("/api/v1/" + path, {
    ...init,
    credentials: "same-origin",
    cache: "no-store",
  });
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({})))?.detail;
    throw new Failure(
      response.status,
      typeof detail === "string" ? detail : "",
    );
  }
  return response.json() as Promise<T>;
}
export function problem(error: unknown): string {
  if (!(error instanceof Failure))
    return "Cannot reach the local API. Check that the server is running.";
  if (error.status === 409)
    return "Settings changed, the repository already exists, or verification expired. Reload and verify the project again.";
  if (error.status === 403)
    return "Session verification failed. Reload this page and sign in again.";
  const code = error.message;
  if (code.includes("credential"))
    return "Check the GitHub credential on the API server for this owner type.";
  if (code === "rate_limited")
    return "GitHub rate limit reached. Wait before verifying again.";
  if (code.startsWith("project_"))
    return "Board unavailable. Check the GitHub Project number and grant the server access to the board.";
  if (code.startsWith("branch_"))
    return "Check the target branch name and GitHub read access.";
  if (code.startsWith("repository_") || code === "owner_mismatch")
    return "Check the repository, account type and GitHub access.";
  if (/^(option|field)_/.test(code))
    return "Check the board’s Status field and Todo, In Progress and Done options.";
  return "Check the repository, branch, board number and model IDs, then try again.";
}
