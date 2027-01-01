import { isLive } from "../config";
import { Examples } from "../ui/examples";
import { LiveOff } from "../ui/live-off";
import { QuestionPage } from "../ui/question-page";

export default function Home() {
  const live = isLive();
  return (
    <>
      <h1 className="text-3xl font-semibold">NTSB Report Q&amp;A</h1>
      <p className="mt-3 text-slate-700">
        {live ? "Ask about" : "An app that answers questions about"} aviation accident reports.
        Every statement in an answer has an exact quote from a report. If the app cannot find the
        answer, it says so.
      </p>
      {live ? (
        <QuestionPage examples={<Examples />} />
      ) : (
        <>
          <LiveOff />
          <Examples />
        </>
      )}
    </>
  );
}
