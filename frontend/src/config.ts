/** The two settings of the page. Both are public: every visitor can see them. */
const API_URL = /^(https:\/\/[a-z0-9.-]+|http:\/\/(localhost|127\.0\.0\.1))(:\d+)?$/;

export function checkApiUrl(value: string | undefined): string {
  if (value === undefined || !API_URL.test(value)) {
    throw new Error(
      `NEXT_PUBLIC_API_URL must be an address like https://api.example.com, without a path ` +
        `or a slash at the end (http only for localhost). It is: ${value ?? "not set"}`,
    );
  }
  return value;
}

/** Next.js replaces the variable with its value during the build. */
export function apiUrl(): string {
  return checkApiUrl(process.env.NEXT_PUBLIC_API_URL);
}

/** Not set means live, so a build that forgets both settings stops at the missing address. */
export function checkLive(value: string | undefined): boolean {
  if (value !== undefined && value !== "on" && value !== "off") {
    throw new Error(`NEXT_PUBLIC_LIVE must be "on" or "off". It is: ${value}`);
  }
  return value !== "off";
}

/** false: recorded mode (D-036). The page has no question form and calls no backend. */
export function isLive(): boolean {
  return checkLive(process.env.NEXT_PUBLIC_LIVE);
}
