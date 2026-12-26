import { api, type Schema } from "./api";

export const modelResults: Record<string, string> = {
  available: "Available · required capabilities listed",
  unavailable:
    "Unavailable for this key. Check the ID or select another model.",
  missing_tools:
    "Missing tools or tool choice. Select a model with both capabilities.",
  missing_format:
    "Missing structured output support. Select a model with response formatting.",
  missing_key: "Configure the OpenRouter API key on the server.",
  invalid_key: "OpenRouter rejected the server key. Check the credential.",
  exhausted:
    "The OpenRouter key has reached its limit. Check its remaining credit.",
  access_denied: "OpenRouter denied catalog access. Check the key permissions.",
  rate_limit: "OpenRouter rate limit reached. Wait and test again.",
  catalog_error:
    "Could not verify the catalog. Check the server connection and retry.",
};
export function testModels(
  models: Schema["Models"],
  csrf: string,
  signal?: AbortSignal,
) {
  return api<Record<string, string>>("models/test", {
    method: "POST",
    headers: { "X-CSRF-Token": csrf, "Content-Type": "application/json" },
    body: JSON.stringify(models),
    signal,
  });
}
