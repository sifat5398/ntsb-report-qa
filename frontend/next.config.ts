import type { NextConfig } from "next";

import { checkApiUrl, isLive } from "./src/config";

// A live build without a valid API address stops here, not on the visitor's screen.
if (isLive()) checkApiUrl(process.env.NEXT_PUBLIC_API_URL);

const config: NextConfig = {
  output: "export", // plain files in out/, no Next.js server
  trailingSlash: true, // how-it-works/index.html, which every static host can serve
  reactStrictMode: true,
  // Next.js must not write a file with AI instructions (AGENTS.md) into our repo.
  agentRules: false,
  experimental: { agentUpgrade: false },
  turbopack: {
    root: process.cwd(), // not a folder above, if one has a lockfile too
    // Recorded mode: leave the code that calls the backend out of the build (D-036).
    resolveAlias: isLive() ? {} : { "../ui/question-page": "./src/ui/no-question-page.tsx" },
  },
};

export default config;
