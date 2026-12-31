/** The texts of the wait after a 429. Pure functions; the clock is in ui/use-wait.ts. */
export const WAIT_OVER = "You can ask again now.";

/** A screen reader hears the wait at the start, at these steps (seconds) and at the end. */
const SPOKEN_STEPS = [3600, 600, 60, 10];

const again = (time: string) => `You can ask again in ${time}.`;
const count = (n: number, unit: string) => `${n} ${unit}${n === 1 ? "" : "s"}`;

/** Rounded up, so it never promises too much: "1 minute", "10 minutes", "5 hours". */
function roughTime(seconds: number): string {
  const minutes = Math.ceil(seconds / 60);
  return minutes < 90 ? count(minutes, "minute") : count(Math.ceil(seconds / 3600), "hour");
}

export function waitText(seconds: number): string {
  return again(seconds < 90 ? count(seconds, "second") : roughTime(seconds));
}

/** Changes every second: "42 s", "9 min 05 s", "4 h 59 min 58 s". */
export function liveText(left: number): string {
  if (left <= 0) return WAIT_OVER;
  const pad = (n: number) => String(n).padStart(2, "0");
  const [h, min, s] = [Math.floor(left / 3600), Math.floor(left / 60) % 60, left % 60];
  if (h > 0) return again(`${h} h ${pad(min)} min ${pad(s)} s`);
  return again(min > 0 ? `${min} min ${pad(s)} s` : `${s} s`);
}

/** Never counts seconds: for the shared limit, and for visitors who want less motion. */
export function calmText(left: number): string {
  return left <= 0 ? WAIT_OVER : again(roughTime(left));
}

/** For the daily limits. Changes together with the countdown. null: the server gave no time. */
export function startsAgainText(left: number | null): string {
  if (left === null) return "It starts again at midnight UTC.";
  return left <= 0
    ? "It has started again."
    : `It starts again in about ${roughTime(left)} (midnight UTC).`;
}

/** The same text until the next step, so a live region stays silent in between. */
export function spokenText(left: number, total: number): string {
  if (left <= 0) return WAIT_OVER;
  // A step just after the start would only repeat the first announcement.
  const passed = SPOKEN_STEPS.filter((step) => left <= step && step * 1.5 <= total);
  return waitText(passed.length > 0 ? Math.min(...passed) : total);
}
