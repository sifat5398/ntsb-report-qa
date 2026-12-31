/**
 * The three messages of a 429. All have the code "rate_limited", so the page compares the
 * exact text. A backend test fails when this text and the backend's differ.
 */
export const LIMIT_MESSAGES = {
  per_minute: "Too many questions in one minute. Please wait and try again.",
  per_day: "You have reached today's question limit. It resets at midnight UTC.",
  per_day_total: "The app has reached today's question limit. It resets at midnight UTC.",
} as const;
