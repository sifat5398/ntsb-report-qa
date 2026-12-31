"use client";

import { useEffect, useRef, useState } from "react";

import { ask, listDocuments, type Result } from "../api/client";
import type { AskResponse, DocumentsResponse } from "../api/schema";
import { limitOf } from "../limits";
import { failureMessage, refusalMessage, type Message } from "../messages";
import { startsAgainText } from "../wait";
import { Answer } from "./answer";
import { QuestionForm } from "./question-form";
import { Reports } from "./reports";
import { useBackend, type BackendState } from "./use-backend";
import { useWait } from "./use-wait";

type Asked = { question: string; result: Result<AskResponse> | null }; // null: still running

export function QuestionPage() {
  const backend = useBackend();
  const [documents, setDocuments] = useState<Result<DocumentsResponse> | null>(null);
  const [asked, setAsked] = useState<Asked | null>(null);
  const { wait, start: startWait, clear: clearWait } = useWait();
  const request = useRef<AbortController | null>(null);

  const ready = backend.state === "ready";
  useEffect(() => {
    if (!ready) return;
    const controller = new AbortController();
    void listDocuments({ signal: controller.signal }).then((result) => {
      if (!controller.signal.aborted) setDocuments(result);
    });
    return () => controller.abort();
  }, [ready]);

  useEffect(() => () => request.current?.abort(), []); // the page closes

  async function send(question: string) {
    const controller = new AbortController();
    request.current = controller;
    setAsked({ question, result: null });
    clearWait();
    const result = await ask({ question }, { signal: controller.signal });
    if (controller.signal.aborted) return;
    setAsked({ question, result });
    // The server decides: every 429 starts its own wait, and the page never asks by itself.
    if (result.ok || limitOf(result.failure) === null) return;
    const seconds = result.failure.kind === "http" ? result.failure.retryAfterSeconds : null;
    if (seconds !== null) startWait(seconds);
  }

  const running = asked !== null && asked.result === null;
  const response = asked?.result?.ok ? asked.result.data : null;
  const limit = asked?.result?.ok === false ? limitOf(asked.result.failure) : null;
  const status = asked === null ? null : askStatus(asked.result);

  return (
    <>
      <BackendStatus state={backend.state} onRetry={backend.retry} />
      <QuestionForm
        ready={ready}
        running={running}
        wait={wait}
        countSeconds={limit !== "per_day_total"}
        onAsk={(question) => void send(question)}
      />

      <section aria-label="Result" aria-busy={running} className="mt-8">
        {asked !== null && (
          <p className="break-words text-slate-600">You asked: {asked.question}</p>
        )}
        {/* Always on the page, so a screen reader notices when its text changes. */}
        <div role="status" className="mt-2">
          {status !== null && (
            <>
              <h2 className={`text-xl font-semibold ${status.problem ? "text-red-700" : ""}`}>
                {status.title}
              </h2>
              <p>{status.text}</p>
            </>
          )}
        </div>
        {/* Outside the live region: it changes, and the wait is already read out. */}
        {(limit === "per_day" || limit === "per_day_total") && (
          <p>{startsAgainText(wait === null ? null : wait.left)}</p>
        )}
        {response !== null && !response.refused && (
          <Answer
            response={response}
            documents={documents?.ok === true ? documents.data.documents : []}
          />
        )}
        {limit === "per_day_total" && <ExamplesPlaceholder />}
      </section>

      <Reports result={documents} />
    </>
  );
}

/** Step 6 replaces this with real recorded answers (D-035). */
function ExamplesPlaceholder() {
  return (
    <div className="mt-4 rounded border-2 border-dashed border-slate-500 p-4">
      <h3 className="font-semibold">Recorded examples (placeholder)</h3>
      <p>The recorded examples are not ready yet. They will appear here.</p>
    </div>
  );
}

function askStatus(result: Result<AskResponse> | null): Message {
  if (result === null) {
    return { title: "Searching the reports…", text: "This can take up to 60 seconds." };
  }
  if (!result.ok) return failureMessage(result.failure);
  if (result.data.refused) return refusalMessage(result.data.refusal_reason);
  const count = result.data.claims.length;
  return {
    title: "Answer",
    text:
      count === 1
        ? "1 statement, with its exact quote from a report."
        : `${count} statements, each with its exact quote from a report.`,
  };
}

const BACKEND_TEXT: Record<BackendState, string> = {
  connecting: "Connecting to the backend…",
  waking: "The backend is waking up. This can take a minute or more. You can already type.",
  ready: "",
  unreachable: "The backend does not answer.",
};

function BackendStatus({ state, onRetry }: { state: BackendState; onRetry: () => void }) {
  return (
    <div className="mt-6">
      <p role="status" className="text-slate-700">
        {BACKEND_TEXT[state]}
      </p>
      {state === "unreachable" && (
        <button type="button" onClick={onRetry} className="mt-1 text-blue-700 underline">
          Connect again
        </button>
      )}
    </div>
  );
}
