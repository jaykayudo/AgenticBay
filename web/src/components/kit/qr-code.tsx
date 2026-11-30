"use client";

import QRCode from "qrcode";
import { useEffect, useState } from "react";

import { cn } from "@/lib/utils";

/** A QR code of `value` (an address or a payment URI), drawn in the browser. */
export function QrCode({
  value,
  size = 168,
  label,
  className,
}: {
  value: string;
  size?: number;
  label: string;
  className?: string;
}) {
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    QRCode.toDataURL(value, { margin: 1, width: size * 2, errorCorrectionLevel: "M" })
      .then((url) => !cancelled && setSrc(url))
      .catch(() => !cancelled && setSrc(null));
    return () => {
      cancelled = true;
    };
  }, [value, size]);
  return (
    <div
      className={cn("rounded-xl border bg-white p-2", className)}
      style={{ width: size + 18, height: size + 18 }}
    >
      {src ? (
        // eslint-disable-next-line @next/next/no-img-element -- a generated data URL
        <img src={src} alt={label} width={size} height={size} />
      ) : (
        <div aria-hidden className="size-full animate-pulse rounded-md bg-muted" />
      )}
    </div>
  );
}
