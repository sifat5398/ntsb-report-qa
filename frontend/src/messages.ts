/** What the page says when there is no answer. One place for all texts (table in D-035). */
import type { Failure } from "./api/client";
import type { RefusalReason } from "./api/schema";
import { LIMIT_MESSAGES } from "./limits";

export type Message = { title: string; text: string };

const NOT_FOUND: Message = {
  title: "I don't know",
  text: "The app did not find the answer in the reports. It does not guess.",
};
const NOT_VERIFIED: Message = {
  title: "The answer could not be verified",
  text:
    "The model wrote an answer, but the app could not match it to an exact quote in the " +
    "reports. So the answer is not shown.",
};

// A new reason in the backend does not compile here until it has a text.
const REFUSALS: Record<RefusalReason, Message> = {
  model_refused: NOT_FOUND,
  no_chunks: NOT_FOUND,
  low_evidence: NOT_FOUND,
  invalid_citation: NOT_VERIFIED,
  no_citation: NOT_VERIFIED,
  invalid_output: NOT_VERIFIED,
  blocked_question: {
    title: "Question blocked by a safety rule",
    text: "The question contains instructions for the app. Please ask only about the reports.",
  },
  blocked_answer: {
    title: "Answer blocked by a safety rule",
    text: "The answer did not pass a safety check, so it is not shown.",
  },
};

export function refusalMessage(reason: string | null): Message {
  return reason !== null && Object.hasOwn(REFUSALS, reason)
    ? REFUSALS[reason as RefusalReason]
    : { title: "No answer", text: "The app did not give an answer." };
}

export function failureMessage(failure: Failure): Message {
  switch (failure.kind) {
    case "timeout":
      return {
        title: "The answer took too long",
        text: "The app stopped waiting after 60 seconds. You can ask again.",
      };
    case "network":
      return {
        title: "No connection to the backend",
        text: "Please check your internet connection and ask again.",
      };
    case "bad_response":
    case "cancelled":
      return { title: "Something went wrong", text: "The reply was not readable. You can ask again." };
    case "http":
      return httpMessage(failure);
  }
}

function httpMessage(failure: Extract<Failure, { kind: "http" }>): Message {
  const wait = waitText(failure.retryAfterSeconds);
  switch (failure.status) {
    case 413:
      return { title: "The question is too long", text: "Please ask a shorter question." };
    case 422:
      return { title: "The question was not accepted", text: failure.message };
    case 429:
      return limitMessage(failure.message, wait);
    case 503:
      return { title: "Not available right now", text: `${failure.message} ${wait}`.trim() };
    default:
      return {
        title: "Something went wrong",
        text: `You can ask again. Error number: ${failure.requestId}`,
      };
  }
}

function limitMessage(message: string, wait: string): Message {
  switch (message) {
    case LIMIT_MESSAGES.per_minute:
      return { title: "Too many questions in one minute", text: wait || "Please wait a minute." };
    case LIMIT_MESSAGES.per_day:
      return {
        title: "You have reached your question limit for today",
        text: `The limit is per visitor. ${wait}`.trim(),
      };
    case LIMIT_MESSAGES.per_day_total:
      return {
        title: "The demo has reached its question limit for today",
        text: `All visitors share this limit. It is not about your own questions. ${wait}`.trim(),
      };
    default:
      return { title: "Too many questions", text: wait || "Please try again later." };
  }
}

export function waitText(seconds: number | null): string {
  if (seconds === null) return "";
  const [count, unit] =
    seconds < 90
      ? [seconds, "second"]
      : seconds < 5400
        ? [Math.ceil(seconds / 60), "minute"]
        : [Math.ceil(seconds / 3600), "hour"];
  return `You can ask again in ${count} ${unit}${count === 1 ? "" : "s"}.`;
}
