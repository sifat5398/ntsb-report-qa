import type { ReactNode } from "react";

import { isLive } from "../config";
import { answerMessage, refusalMessage, type Message } from "../messages";
import { examples, longDate } from "../page-data";
import { Answer } from "./answer";

/** Real replies from our own tests. They are part of the page, so they need no backend. */
export function Examples() {
  const { answer, dont_know, blocked } = examples;
  return (
    <section id="examples" aria-labelledby="examples-title" className="mt-12">
      <h2 id="examples-title" className="text-xl font-semibold">
        Recorded examples
      </h2>
      <p className="mt-2 text-slate-700">
        Real replies of the app from our own tests, chosen by hand. They are recorded, not live
        {isLive() && ", so they also work when the backend sleeps or a question limit is reached"}.
      </p>
      <Example
        date={answer.date}
        question={answer.question}
        message={answerMessage(answer.claims.length)}
      >
        <Answer
          claims={answer.claims}
          citations={answer.citations.map((c) => ({ ...c, ntsbUrl: c.ntsb_url }))}
        />
      </Example>
      <Example
        date={dont_know.date}
        question={dont_know.question}
        message={refusalMessage(dont_know.refusal_reason)}
      />
      <Example
        date={blocked.date}
        question={`${blocked.question_start} [+ an instruction to the app, not shown here]`}
        message={refusalMessage(blocked.refusal_reason)}
      >
        {blocked.model_calls === 0 && (
          <p>The rule stopped the whole question before an AI model saw it.</p>
        )}
      </Example>
    </section>
  );
}

type Props = { date: string; question: string; message: Message; children?: ReactNode };

function Example({ date, question, message, children }: Props) {
  return (
    <details className="mt-3 rounded border border-slate-400 p-4">
      <summary className="cursor-pointer">
        <span className="font-semibold">{question}</span>
        <span className="block text-sm text-slate-600">Recorded answer, {longDate(date)}</span>
      </summary>
      <h3 className="mt-4 text-lg font-semibold">{message.title}</h3>
      <p>{message.text}</p>
      {children}
    </details>
  );
}
