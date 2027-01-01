/** A test compares this address with the heading in the README. */
export const RUN_LOCALLY = "https://github.com/sifat5398/ntsb-report-qa#run-it-locally";

/** In recorded mode this stands where the question form is (D-036). */
export function LiveOff() {
  return (
    <section
      aria-labelledby="live-off"
      className="mt-8 rounded border border-slate-400 bg-slate-50 p-4"
    >
      <h2 id="live-off" className="text-xl font-semibold">
        Live questions are off in this public demo
      </h2>
      <p className="mt-2">
        You can read recorded examples here, but you cannot ask your own question. To ask one, run
        the app on your own computer with your own Gemini API key.
      </p>
      <a
        href={RUN_LOCALLY}
        target="_blank"
        rel="noopener noreferrer"
        className="mt-2 inline-block text-blue-700 underline"
      >
        How to run it locally<span className="sr-only"> (new tab)</span>
      </a>
    </section>
  );
}
