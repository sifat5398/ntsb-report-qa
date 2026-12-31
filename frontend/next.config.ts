import type { NextConfig } from "next";

import { checkApiUrl } from "./src/config";

// A build without a valid API address stops here, not on the visitor's screen.
checkApiUrl(process.env.NEXT_PUBLIC_API_URL);

const config: NextConfig = {
  output: "export", // plain files in out/, no Next.js server
  trailingSlash: true, // how-it-works/index.html, which every static host can serve
  reactStrictMode: true,
  // Next.js must not write a file with AI instructions (AGENTS.md) into our repo.
  agentRules: false,
  experimental: { agentUpgrade: false },
  turbopack: { root: process.cwd() }, // not a folder above, if one has a lockfile too
};

export default config;
