import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "CutChat — chat-to-video editor",
  description:
    "Upload a phone clip, describe the edit in plain language, and get a captioned vertical short back.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
