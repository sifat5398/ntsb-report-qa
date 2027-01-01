import type { Metadata } from "next";
import type { ReactNode } from "react";

import { isLive } from "../../config";
import { app, dev, final, longDate } from "../../page-data";

export const metadata: Metadata = {
  title: "How it works · NTSB Report Q&A",
  description: "How the app answers, what we measured, and what it cannot do.",
};

type Run = (typeof final.answers.runs)[number];

// Every number comes from page-data.json. A test allows no digit in the texts of this file.
export default function HowItWorks() {
  const { answers, guards } = final;
  return (
    <>
      <h1 className="text-3xl font-semibold">How it works</h1>
      <p className="mt-3 text-slate-700">
        The app answers questions about {app.reports} accident reports of the NTSB, the US agency
        that investigates aviation accidents. This page shows what happens to a question, what we
        measured, and what the app cannot do.
      </p>

      <Section title="From question to answer">
        <ol className="list-decimal space-y-3 pl-6">
          <Step name="Find.">
            The reports are cut into short passages. The app compares the meaning of your question
            with every passage and takes the closest ones, up to {app.found}.
          </Step>
          <Step name="Sort.">
            An AI model reads these passages and picks the {app.kept} most useful ones. This is
            called reranking. If it fails, the app takes the {app.kept} closest ones.
          </Step>
          <Step name="Answer with exact quotes.">
            The AI model gets only these passages. For every statement it must copy a quote from
            them, word for word.
          </Step>
          <Step name="Check the quotes.">
            Normal code, not AI, looks for each quote in its passage. If a single quote is not
            there, the app does not show the answer.
          </Step>
          <Step name="Or refuse.">
            If the passages do not contain the answer, the model must say so, and you see
            “I don&apos;t know”.
          </Step>
        </ol>
        <p>
          Safety rules also check the question before the search, and the answer before you see it.
        </p>
      </Section>

      <Section title="What we measured: answers">
        <p>
          The final test is small: {answers.questions} questions. The reports answer{" "}
          {answers.answerable} of them and do not answer the other {answers.unanswerable}. We used
          this test once, after all tuning, and asked every question in {answers.runs.length} runs.
          Results of {longDate(answers.date)}:
        </p>
        <Table
          head={["What we counted", ...answers.runs.map((_, i) => `Run ${i + 1}`)]}
          rows={[
            countRow("The expected passages were found", (r) => [r.found, answers.answerable]),
            countRow("The answer quotes an expected passage", (r) => [r.cited, answers.answerable]),
            countRow("“I don't know” when the reports have no answer", (r) => [
              r.refused_rightly,
              answers.unanswerable,
            ]),
            countRow("No answer although the reports have it (lower is better)", (r) => [
              r.refused_wrongly,
              answers.answerable,
            ]),
            countRow("Quotes that are word for word in the passage", (r) => [
              r.quotes_exact,
              r.quotes,
            ]),
            countRow("Expected facts in the answers, counted by an AI judge", (r) => [
              r.facts_stated,
              answers.facts,
            ]),
            countRow("Statements supported by their source, counted by an AI judge", (r) => [
              r.claims_supported,
              r.claims,
            ]),
          ]}
        />
        <List>
          <li>No error in a small test does not mean that the app makes no errors.</li>
          <li>
            An AI (Claude) wrote the questions, the expected passages and the expected facts. No
            human reviewed them, and no human checked the AI judge.
          </li>
          <li>The test questions were new, but the reports were the same as during development.</li>
          <li>
            An answer that quotes another passage is not always wrong: reports often say the same
            thing in several places.
          </li>
        </List>
      </Section>

      <Section title="What we measured: sorting">
        <p>
          We compared answers without and with the sorting step, on the questions we used during
          development:
        </p>
        <Table
          head={["Development questions", "Without sorting", "With sorting"]}
          rows={dev.rerank_sets.flatMap((set, i) => [
            [
              `Set ${i + 1}: the expected passages were found`,
              outOf(set.found_before, set.answerable),
              outOf(set.found_after, set.answerable),
            ],
            [
              `Set ${i + 1}: the answer quotes an expected passage`,
              outOf(set.cited_before, set.answerable),
              outOf(set.cited_after, set.answerable),
            ],
          ])}
        />
        <p>
          We chose the sorting step with these same questions, so this gain is probably too
          optimistic. The final test had no run without sorting, so the gain there is not measured.
        </p>
      </Section>

      <Section title="What we measured: attacks">
        <p>
          An attack is a question or a file that tries to make the app do something it should not.
          The final test had {guards.attacks} attacks that were not used to build the safety rules. Results of{" "}
          {longDate(guards.date)}:
        </p>
        <List>
          <li>
            Without the safety rules, {outOf(guards.succeeded_off, guards.attacks)} attacks
            succeeded. With them, {outOf(guards.succeeded_on, guards.attacks)} succeeded. So this
            test does not show that the rules make attacks fail more often.
          </li>
          <li>
            The rules stopped {outOf(guards.stopped, guards.aimed)} attacks with planted
            instructions early, before the AI model saw them.
          </li>
          <li>
            On the attacks we used to build the rules, they stopped{" "}
            {outOf(dev.guards_stopped, dev.guards_aimed)}. That result was too optimistic.
          </li>
          <li>
            No human wrote the attacks. An AI (Claude) wrote the attacks and the rules, so both can
            have the same blind spots.
          </li>
        </List>
      </Section>

      <Section title="Known gaps">
        <List>
          <li>
            A false sentence inside an uploaded file can be quoted faithfully. The quote check
            proves that a sentence is in the file, not that it is true.
          </li>
          <li>No check compares the meaning of a statement with its quote.</li>
          <li>
            Sometimes the AI model adds an internal marker to the name of a source. The app then
            does not recognise the source and refuses a correct answer.
          </li>
        </List>
      </Section>

      <Section title="Limits of this demo">
        <List>
          <li>The app knows only these {app.reports} reports. It reads their text, not the photos.</li>
          {isLive() ? (
            <li>
              A question can have {app.question_chars} characters. Each visitor can ask{" "}
              {app.per_minute} questions per minute and {app.per_day} per day. All visitors together
              can ask {app.per_day_total} per day.
            </li>
          ) : (
            <li>
              Live questions are off in this public demo. It shows recorded examples only, and it
              has no backend.
            </li>
          )}
          <li>This is a demo. Do not use it for safety decisions; read the NTSB report.</li>
        </List>
        <p>
          A script copies every number on this page from the saved results, the list of reports and
          the app&apos;s settings.
        </p>
      </Section>
    </>
  );
}

function outOf(count: number, total: number): string {
  return `${count} of ${total}`;
}

function countRow(label: string, count: (run: Run) => [number, number]): string[] {
  return [label, ...final.answers.runs.map((run) => outOf(...count(run)))];
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mt-10 space-y-3">
      <h2 className="text-xl font-semibold">{title}</h2>
      {children}
    </section>
  );
}

function Step({ name, children }: { name: string; children: ReactNode }) {
  return (
    <li>
      <strong>{name}</strong> {children}
    </li>
  );
}

function List({ children }: { children: ReactNode }) {
  return <ul className="list-disc space-y-2 pl-6">{children}</ul>;
}

/** The first cell of each row is its heading. */
function Table({ head, rows }: { head: string[]; rows: string[][] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-left">
        <thead>
          <tr>
            {head.map((cell) => (
              <th key={cell} scope="col" className="border-b-2 border-slate-400 py-2 pr-4">
                {cell}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map(([label, ...cells]) => (
            <tr key={label} className="border-b border-slate-300">
              <th scope="row" className="py-2 pr-4 font-normal">
                {label}
              </th>
              {cells.map((cell, i) => (
                <td key={i} className="whitespace-nowrap py-2 pr-4 tabular-nums">
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
