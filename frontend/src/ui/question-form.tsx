import { useEffect, useRef, useState, type SyntheticEvent } from "react";

import { MAX_QUESTION_CHARS } from "../api/schema";
import type { Wait } from "./use-wait";
import { WaitNotice } from "./wait-notice";

type Props = {
  ready: boolean; // the backend is awake
  running: boolean; // a question is on its way
  wait: Wait | null; // after a 429
  countSeconds: boolean; // show every second of the wait
  onAsk: (question: string) => void;
};

/** Counts like the backend. text.length would count most emoji as 2. */
export function countChars(text: string): number {
  return [...text].length;
}

export function QuestionForm({ ready, running, wait, countSeconds, onAsk }: Props) {
  const [question, setQuestion] = useState("");
  const [error, setError] = useState<string | null>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const buttonWasUsed = useRef(false);

  // A disabled button loses the keyboard focus. Give it back, unless the user moved on.
  useEffect(() => {
    if (running || !buttonWasUsed.current) return;
    buttonWasUsed.current = false;
    if (document.activeElement === document.body) button.current?.focus({ preventScroll: true });
  }, [running]);

  const length = countChars(question);
  const tooLong = length > MAX_QUESTION_CHARS;
  const waiting = wait !== null && wait.left > 0;

  function submit(event: SyntheticEvent) {
    event.preventDefault();
    if (running || waiting || !ready) return;
    const problem =
      question.trim() === ""
        ? "Please type a question."
        : tooLong
          ? `The question is too long. The limit is ${MAX_QUESTION_CHARS} characters.`
          : null;
    setError(problem);
    if (problem !== null) {
      input.current?.focus();
      return;
    }
    buttonWasUsed.current = true;
    onAsk(question);
  }

  return (
    <form onSubmit={submit} noValidate className="mt-8">
      <label htmlFor="question" className="block font-semibold">
        Your question about the reports
      </label>
      <textarea
        id="question"
        ref={input}
        rows={3}
        value={question}
        onChange={(event) => {
          setQuestion(event.target.value);
          setError(null);
        }}
        aria-invalid={error !== null || tooLong}
        aria-describedby="question-count question-privacy question-error"
        className="mt-2 block w-full rounded border border-slate-500 p-3"
      />
      <p
        id="question-count"
        className={`mt-1 text-sm ${tooLong ? "font-semibold" : "text-slate-600"}`}
      >
        {length} of {MAX_QUESTION_CHARS} characters
      </p>
      <p id="question-error" role="alert" className="text-sm font-semibold">
        {error}
      </p>
      <p id="question-privacy" className="mt-2 text-sm text-slate-600">
        Your question is sent to Google&apos;s Gemini API, and Google may use it to improve its
        products. This app does not log your question. Do not type personal or confidential
        information.
      </p>
      <button
        type="submit"
        ref={button}
        disabled={running || !ready}
        // Off during the wait too, but it keeps the keyboard focus: submit() does nothing.
        aria-disabled={waiting}
        aria-describedby="question-wait"
        className={`mt-3 rounded px-5 py-2 font-semibold text-white disabled:cursor-not-allowed disabled:bg-slate-500 ${
          waiting ? "cursor-not-allowed bg-slate-500" : "bg-blue-700 hover:bg-blue-800"
        }`}
      >
        Ask
      </button>
      <WaitNotice id="question-wait" wait={wait} everySecond={countSeconds} />
    </form>
  );
}
