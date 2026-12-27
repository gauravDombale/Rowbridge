import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import { Providers } from "@/components/providers";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: "Rowbridge", template: "%s · Rowbridge" },
  description: "Turns messy contact spreadsheets into clean CRM records, and asks when unsure.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body className="flex min-h-dvh flex-col bg-page text-ink antialiased">
        <a
          href="#main"
          className="sr-only focus:not-sr-only focus:absolute focus:m-2 focus:bg-panel focus:p-3"
        >
          Skip to the content
        </a>
        <header className="border-line border-b bg-panel">
          <nav
            aria-label="Main"
            className="mx-auto flex max-w-5xl items-center justify-between px-4 sm:px-6"
          >
            <Link href="/" className="py-4 font-semibold text-lg tracking-tight">
              Rowbridge
            </Link>
            <Link href="/results" className="py-4 text-soft underline-offset-4 hover:underline">
              Test results
            </Link>
          </nav>
        </header>
        <main id="main" className="mx-auto w-full max-w-5xl flex-1 px-4 py-8 sm:px-6 sm:py-12">
          <Providers>{children}</Providers>
        </main>
      </body>
    </html>
  );
}
