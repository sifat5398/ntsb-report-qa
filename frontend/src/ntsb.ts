/** The backend sends only such links. The page checks again before it makes one. */
export function isNtsbLink(url: string): boolean {
  return /^https:\/\/data\.ntsb\.gov\/[A-Za-z0-9/_-]+$/.test(url);
}
