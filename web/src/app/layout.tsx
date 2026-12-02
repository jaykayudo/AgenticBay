import type { Metadata } from "next";
import { Bricolage_Grotesque, IBM_Plex_Mono, Manrope } from "next/font/google";

import { Toaster } from "@/components/ui/sonner";
import { SITE_URL } from "@/lib/config";

import { Providers } from "./providers";

import "./globals.css";

const appSans = Manrope({ variable: "--font-app-sans", subsets: ["latin"] });

/** Headlines (D-111). */
const appDisplay = Bricolage_Grotesque({
  variable: "--font-app-display",
  subsets: ["latin"],
  weight: ["500", "600", "700", "800"],
});

const appMono = IBM_Plex_Mono({
  variable: "--font-app-mono",
  weight: ["400", "500"],
  subsets: ["latin"],
});

export const metadata: Metadata = {
  metadataBase: new URL(SITE_URL),
  title: { default: "Agentic Bay", template: "%s · Agentic Bay" },
  description: "Say what you need. Your agent hires the rest.",
  openGraph: { siteName: "Agentic Bay", type: "website" },
  twitter: { card: "summary_large_image" },
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html
      lang="en"
      suppressHydrationWarning
      className={`${appSans.variable} ${appDisplay.variable} ${appMono.variable} h-full antialiased`}
    >
      <body className="flex min-h-full flex-col bg-background text-foreground">
        <Providers>
          {children}
          <Toaster />
        </Providers>
      </body>
    </html>
  );
}
