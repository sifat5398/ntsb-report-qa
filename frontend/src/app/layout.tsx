import type { Metadata } from "next";
import type { ReactNode } from "react";

import "./globals.css";

export const metadata: Metadata = {
  title: "NTSB Report Q&A",
  description: "Questions about 24 aviation accident reports, answered with exact quotes.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      {/* Some browser extensions add attributes to <body>. This hides the warning about them
          for this one element only, not for the page inside it. */}
      <body className="bg-white text-slate-900 antialiased" suppressHydrationWarning>
        {children}
      </body>
    </html>
  );
}
