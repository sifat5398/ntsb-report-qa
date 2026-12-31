/** The only setting of the page. It is public: every visitor can see it. */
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
