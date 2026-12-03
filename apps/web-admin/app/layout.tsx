import type { Metadata } from "next";
import "./globals.css";
import "./console.css";
import "./product.css";
import { Shell } from "../components/Shell";

export const metadata: Metadata = {
  title: "知澜智析 · MindVision",
  description: "知澜智析多智能体分析工作台",
  icons: { icon: "/mindvision-mark.svg" },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-CN">
      <body>
        <Shell>{children}</Shell>
      </body>
    </html>
  );
}
