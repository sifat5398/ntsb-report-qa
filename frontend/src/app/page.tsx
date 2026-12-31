import { Reports } from "./reports";

export default function Home() {
  return (
    <main className="mx-auto max-w-3xl px-4 py-10">
      <h1 className="text-3xl font-semibold">NTSB Report Q&amp;A</h1>
      <p className="mt-3 text-slate-700">
        Answers about aviation accident reports, with exact quotes from the source. The question
        form comes in the next step.
      </p>
      <Reports />
    </main>
  );
}
