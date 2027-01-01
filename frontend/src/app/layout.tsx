import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";

import { isLive } from "../config";
import { app } from "../page-data";
import "./globals.css";

export const metadata: Metadata = {
  title: "NTSB Report Q&A",
  description: `Questions about ${app.reports} aviation accident reports, answered with exact quotes.`,
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      {/* Some browser extensions add attributes to <body>. This hides the warning about them
          for this one element only, not for the page inside it. */}
      <body className="bg-white text-slate-900 antialiased" suppressHydrationWarning>
        <nav aria-label="Pages" className="mx-auto flex max-w-3xl gap-6 px-4 pt-6">
          <Link href="/" className="text-blue-700 underline">
            {isLive() ? "Ask a question" : "Examples"}
          </Link>
          <Link href="/how-it-works" className="text-blue-700 underline">
            How it works
          </Link>
        </nav>
        <main className="mx-auto max-w-3xl px-4 py-8">{children}</main>
      </body>
    </html>
  );
}
