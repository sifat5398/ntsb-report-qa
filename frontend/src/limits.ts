import type { Failure } from "./api/client";

/**
 * The three messages of a 429. All have the code "rate_limited", so the page compares the
 * exact text. A backend test fails when this text and the backend's differ.
 */
export const LIMIT_MESSAGES = {
  per_minute: "Too many questions in one minute. Please wait and try again.",
  per_day: "You have reached today's question limit. It resets at midnight UTC.",
  per_day_total: "The app has reached today's question limit. It resets at midnight UTC.",
} as const;

export type Limit = keyof typeof LIMIT_MESSAGES | "unknown";

/** Which limit was reached. null: the failure is not a 429. */
export function limitOf(failure: Failure): Limit | null {
  if (failure.kind !== "http" || failure.status !== 429) return null;
  const names = Object.keys(LIMIT_MESSAGES) as (keyof typeof LIMIT_MESSAGES)[];
  return names.find((name) => LIMIT_MESSAGES[name] === failure.message) ?? "unknown";
}
