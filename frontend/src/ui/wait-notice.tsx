import { calmText, liveText, spokenText } from "../wait";
import type { Wait } from "./use-wait";

type Props = { id: string; wait: Wait | null; everySecond: boolean };

/** The wait next to the button: one text to see, another one for screen readers. */
export function WaitNotice({ id, wait, everySecond }: Props) {
  return (
    <div className="mt-2 text-slate-700">
      {/* Always on the page, so a screen reader notices when its text changes. */}
      <p id={id} role="status" className="sr-only">
        {wait && spokenText(wait.left, wait.total)}
      </p>
      {wait && (
        <p aria-hidden="true" data-testid="wait" className="tabular-nums">
          {everySecond ? (
            <>
              <span className="motion-reduce:hidden">{liveText(wait.left)}</span>
              <span className="hidden motion-reduce:inline">{calmText(wait.left)}</span>
            </>
          ) : (
            calmText(wait.left)
          )}
        </p>
      )}
    </div>
  );
}
