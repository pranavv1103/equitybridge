import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "EquityBridge | Private markets, made clearer",
  description:
    "A simulated private-company marketplace for exploring synthetic listings and indicative share prices.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}