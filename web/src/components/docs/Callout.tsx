import { AlertCircle, CheckCircle, Info, AlertTriangle } from "lucide-react";

type CalloutType = "info" | "warning" | "error" | "success";

interface CalloutProps {
  type?: CalloutType;
  title?: string;
  children: React.ReactNode;
}

// The status tokens meet AA contrast on their own tint (see globals.css)
const config: Record<CalloutType, { icon: React.ElementType; className: string }> = {
  info: {
    icon: Info,
    className:
      "border-status-info/30 bg-status-info/5 [&_svg]:text-status-info [&_.callout-title]:text-status-info",
  },
  warning: {
    icon: AlertTriangle,
    className:
      "border-status-warning/30 bg-status-warning/5 [&_svg]:text-status-warning [&_.callout-title]:text-status-warning",
  },
  error: {
    icon: AlertCircle,
    className:
      "border-status-danger/30 bg-status-danger/5 [&_svg]:text-status-danger [&_.callout-title]:text-status-danger",
  },
  success: {
    icon: CheckCircle,
    className:
      "border-status-success/30 bg-status-success/5 [&_svg]:text-status-success [&_.callout-title]:text-status-success",
  },
};

export function Callout({ type = "info", title, children }: CalloutProps) {
  const { icon: Icon, className } = config[type];

  return (
    <div className={`my-6 flex gap-3 rounded-lg border p-4 ${className}`}>
      <Icon className="mt-0.5 size-4 shrink-0" />
      <div className="min-w-0 flex-1 text-sm">
        {title && <p className="callout-title mb-1 font-semibold">{title}</p>}
        <div className="text-foreground [&_p]:text-foreground [&>p]:m-0">{children}</div>
      </div>
    </div>
  );
}
