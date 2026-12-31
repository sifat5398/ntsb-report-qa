/** What the page says when there is no answer. One place for all texts (table in D-035). */
import type { Failure } from "./api/client";
import { MAX_QUESTION_CHARS, type RefusalReason } from "./api/schema";
import { limitOf, type Limit } from "./limits";
import { waitText } from "./wait";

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
  switch (failure.status) {
    case 413:
      return { title: "The question is too long", text: `Please ask a shorter question, with at most ${MAX_QUESTION_CHARS} characters.` };
    case 422:
      return notAccepted(failure.message);
    case 429:
      return LIMITS[limitOf(failure) ?? "unknown"];
    case 503:
      return { title: "Not available right now", text: `${failure.message} ${waitText(failure.retryAfterSeconds)}`.trim() };
    default:
      return {
        title: "Something went wrong",
        text: `You can ask again. Error number: ${failure.requestId}`,
      };
  }
}

// How long to wait is not here: the countdown next to the button shows it.
const LIMITS: Record<Limit, Message> = {
  per_minute: {
    title: "Too many questions in one minute",
    text: "This question was not answered. It is still in the field above.",
  },
  per_day: {
    title: "You have reached your question limit for today",
    text: "The limit is per visitor. It starts again at midnight UTC.",
  },
  per_day_total: {
    title: "The demo has reached its question limit for today",
    text:
      "All visitors share this limit. It is not about your own questions. It starts again at " +
      "midnight UTC. Until then, see the recorded examples below.",
  },
  unknown: {
    title: "Too many questions",
    text: "This question was not answered. Please wait before you ask again.",
  },
};

/**
 * The backend's own text is for developers ("question: String should have ..."). It starts
 * with the name of the wrong field, and only that name decides what the page says.
 */
function notAccepted(message: string): Message {
  return message.startsWith("question: ")
    ? {
        title: "Please check your question",
        text:
          `A question needs 1 to ${MAX_QUESTION_CHARS} characters, without invisible control ` +
          "characters. If you pasted the text, try to type it.",
      }
    : {
        title: "The question was not accepted",
        text: "The page and the backend do not fit together. Please reload the page and ask again.",
      };
}
