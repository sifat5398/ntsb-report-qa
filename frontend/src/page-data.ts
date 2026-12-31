/** Recorded examples and measured numbers. Made by `make page-data`, never edited by hand. */
import data from "./data/page-data.json";

export const { examples, app, dev, final } = data;

/** "2026-12-15" as "15 December 2026" */
export function longDate(date: string): string {
  return new Intl.DateTimeFormat("en-GB", { dateStyle: "long", timeZone: "UTC" }).format(
    new Date(date),
  );
}
