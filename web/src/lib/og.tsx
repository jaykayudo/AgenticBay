import { ImageResponse } from "next/og";

export const OG_SIZE = { width: 1200, height: 630 };

/** The shared Open Graph card: brand mark, a big title and a line under it. */
export function ogCard({
  eyebrow,
  title,
  subtitle,
}: {
  eyebrow?: string;
  title: string;
  subtitle?: string;
}) {
  return new ImageResponse(
    <div
      style={{
        width: "100%",
        height: "100%",
        display: "flex",
        flexDirection: "column",
        justifyContent: "space-between",
        padding: 72,
        background: "linear-gradient(135deg, #f6f7fb 0%, #ece9ff 100%)",
        color: "#111827",
        fontFamily: "sans-serif",
      }}
    >
      <div
        style={{ display: "flex", alignItems: "center", gap: 16, fontSize: 34, fontWeight: 700 }}
      >
        {/* The LogoMark (components/shell/logo.tsx) with fixed brand colors */}
        <svg width="56" height="56" viewBox="0 0 24 24">
          <rect width="24" height="24" rx="7" fill="#5f4fd8" />
          <path
            d="M8 15.5 12 8.5l4 7M8 15.5h8"
            fill="none"
            stroke="#f8f7ff"
            strokeWidth="1.8"
            strokeLinecap="round"
          />
          <circle cx="12" cy="8.5" r="2" fill="#f8f7ff" />
          <circle cx="8" cy="15.5" r="2" fill="#f8f7ff" />
          <circle cx="16" cy="15.5" r="2" fill="#f8f7ff" />
        </svg>
        AgenticBay
      </div>
      <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
        {eyebrow ? (
          <div style={{ fontSize: 30, color: "#5f4fd8", fontWeight: 600 }}>{eyebrow}</div>
        ) : null}
        <div
          style={{
            fontSize: title.length > 40 ? 64 : 80,
            fontWeight: 800,
            lineHeight: 1.05,
            letterSpacing: -2,
          }}
        >
          {title}
        </div>
        {subtitle ? (
          <div style={{ fontSize: 32, color: "#4b5563", lineHeight: 1.3 }}>{subtitle}</div>
        ) : null}
      </div>
    </div>,
    OG_SIZE
  );
}
