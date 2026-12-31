import { QuestionPage } from "../ui/question-page";

export default function Home() {
  return (
    <main className="mx-auto max-w-3xl px-4 py-10">
      <h1 className="text-3xl font-semibold">NTSB Report Q&amp;A</h1>
      <p className="mt-3 text-slate-700">
        Ask about aviation accident reports. Every statement in an answer has an exact quote from
        a report. If the app cannot find the answer, it says so.
      </p>
      <QuestionPage />
    </main>
  );
}
