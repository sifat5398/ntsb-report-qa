import { expect, test } from "vitest";

import { calmText, liveText, spokenText, startsAgainText, WAIT_OVER, waitText } from "../src/wait";

test.each([
  [1, "You can ask again in 1 second."],
  [89, "You can ask again in 89 seconds."],
  [90, "You can ask again in 2 minutes."],
  [5400, "You can ask again in 2 hours."],
])("wait of %s seconds", (seconds, text) => expect(waitText(seconds)).toBe(text));

test.each([
  [17_998, "You can ask again in 4 h 59 min 58 s."],
  [3600, "You can ask again in 1 h 00 min 00 s."],
  [545, "You can ask again in 9 min 05 s."],
  [60, "You can ask again in 1 min 00 s."],
  [9, "You can ask again in 9 s."],
  [0, WAIT_OVER],
])("live: %s seconds", (left, text) => expect(liveText(left)).toBe(text));

test.each([
  [18_000, "You can ask again in 5 hours."],
  [600, "You can ask again in 10 minutes."],
  [61, "You can ask again in 2 minutes."],
  [60, "You can ask again in 1 minute."],
  [5, "You can ask again in 1 minute."],
  [0, WAIT_OVER],
])("calm: %s seconds", (left, text) => expect(calmText(left)).toBe(text));

test.each([
  [18_000, "It starts again in about 5 hours (midnight UTC)."],
  [14_398, "It starts again in about 4 hours (midnight UTC)."],
  [2400, "It starts again in about 40 minutes (midnight UTC)."],
  [0, "It has started again."],
  [null, "It starts again at midnight UTC."],
])("daily limit, %s seconds left", (left, text) => expect(startsAgainText(left)).toBe(text));

/** Every different announcement of a whole wait, in order. */
function announcements(total: number): string[] {
  const all: string[] = [];
  for (let left = total; left >= 0; left--) {
    const text = spokenText(left, total);
    if (all.at(-1) !== text) all.push(text);
  }
  return all.map((text) => text.replace("You can ask again ", ""));
}

test("a screen reader hears the start, a few steps and the end", () => {
  expect(announcements(5)).toEqual(["in 5 seconds.", "now."]);
  expect(announcements(42)).toEqual(["in 42 seconds.", "in 10 seconds.", "now."]);
  expect(announcements(60)).toEqual(["in 60 seconds.", "in 10 seconds.", "now."]);
  expect(announcements(86_400)).toEqual([
    "in 24 hours.", "in 60 minutes.", "in 10 minutes.", "in 60 seconds.", "in 10 seconds.", "now.",
  ]);
});
