import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { AlertTriangle, CheckCircle2, CircleDashed, HelpCircle, Loader2, XCircle } from "lucide-react";
import type { RunStatus, Verdict } from "../api/types";

/** Loads data, and loads it again on demand. Errors are kept for the screen to show with a retry. */
export function useLoad<T>(load: () => Promise<T>, deps: unknown[]) {
  const [data, setData] = useState<T | undefined>();
  const [error, setError] = useState<string>("");
  const [loading, setLoading] = useState(true);
  const latest = useRef(0);
  const reload = useCallback(() => {
    const ticket = ++latest.current;
    setLoading(true);
    return load()
      .then((d) => {
        if (ticket === latest.current) {
          setData(d);
          setError("");
        }
      })
      .catch((e) => ticket === latest.current && setError(e.message ?? String(e)))
      .finally(() => ticket === latest.current && setLoading(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  useEffect(() => {
    reload();
  }, [reload]);
  return { data, error, loading, reload, setData };
}

export function Button({
  children, onClick, kind = "secondary", disabled, busy, title, type = "button", small,
}: {
  children: ReactNode;
  onClick?: () => void;
  kind?: "primary" | "secondary" | "ghost" | "danger";
  disabled?: boolean;
  busy?: boolean;
  title?: string;
  type?: "button" | "submit";
  small?: boolean;
}) {
  return (
    <button type={type} className={`btn btn-${kind}${small ? " btn-small" : ""}`} onClick={onClick} disabled={disabled || busy} title={title}>
      {busy && <Loader2 size={14} className="spin" />}
      {children}
    </button>
  );
}

const VERDICTS: Record<string, { label: string; icon: ReactNode; tone: string }> = {
  worked: { label: "Works", icon: <CheckCircle2 size={14} />, tone: "pass" },
  did_not_work: { label: "Did not work", icon: <XCircle size={14} />, tone: "fail" },
  unclear: { label: "Unclear", icon: <HelpCircle size={14} />, tone: "warn" },
  "": { label: "Not judged", icon: <CircleDashed size={14} />, tone: "muted" },
};

/** Never color alone: an icon and a word too. */
export function VerdictBadge({ verdict, intent }: { verdict: Verdict | undefined; intent?: string }) {
  let v = VERDICTS[verdict ?? ""] ?? VERDICTS[""];
  if (intent === "negative" && verdict === "did_not_work") v = { label: "Accepted bad input", icon: <AlertTriangle size={14} />, tone: "fail" };
  if (intent === "negative" && verdict === "worked") v = { label: "Refused bad input", icon: <CheckCircle2 size={14} />, tone: "pass" };
  return <span className={`badge badge-${v.tone}`}>{v.icon}{v.label}</span>;
}

const STATUSES: Record<RunStatus, { label: string; tone: string }> = {
  running: { label: "Running", tone: "info" },
  completed: { label: "Completed", tone: "pass" },
  failed: { label: "Failed", tone: "fail" },
  stopped: { label: "Stopped", tone: "muted" },
  interrupted: { label: "Interrupted", tone: "warn" },
};

export function RunStatusBadge({ status }: { status: RunStatus }) {
  const s = STATUSES[status] ?? { label: status, tone: "muted" };
  return (
    <span className={`badge badge-${s.tone}`}>
      {status === "running" && <Loader2 size={12} className="spin" />}
      {s.label}
    </span>
  );
}

export function Badge({ children, tone = "muted" }: { children: ReactNode; tone?: string }) {
  return <span className={`badge badge-${tone}`}>{children}</span>;
}

export function Stat({ label, value, tone, hint }: { label: string; value: ReactNode; tone?: string; hint?: string }) {
  return (
    <div className="stat" title={hint}>
      <div className={`stat-value${tone ? ` tone-${tone}` : ""}`}>{value}</div>
      <div className="stat-label">{label}</div>
    </div>
  );
}

export function Empty({ icon, title, children, action }: { icon?: ReactNode; title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      {icon && <div className="empty-icon">{icon}</div>}
      <h3>{title}</h3>
      {children && <p>{children}</p>}
      {action}
    </div>
  );
}

export function ErrorBox({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="error-box" role="alert">
      <AlertTriangle size={16} />
      <span className="selectable">{message}</span>
      {onRetry && <Button small onClick={onRetry}>Try again</Button>}
    </div>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div className="loading">
      <Loader2 size={16} className="spin" /> {label}
    </div>
  );
}

export function Toggle({ checked, onChange, label, hint, disabled }: { checked: boolean; onChange: (v: boolean) => void; label: string; hint?: ReactNode; disabled?: boolean }) {
  return (
    <label className={`toggle${disabled ? " disabled" : ""}`}>
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span className="toggle-track" aria-hidden="true"><span className="toggle-thumb" /></span>
      <span>
        <span className="toggle-label">{label}</span>
        {hint && <span className="field-hint">{hint}</span>}
      </span>
    </label>
  );
}

export function Field({ label, hint, children, error }: { label: string; hint?: ReactNode; children: ReactNode; error?: string }) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {hint && !error && <span className="field-hint">{hint}</span>}
      {error && <span className="field-error">{error}</span>}
    </label>
  );
}

export function Modal({ title, children, onClose, footer, wide }: { title: string; children: ReactNode; onClose: () => void; footer?: ReactNode; wide?: boolean }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={`modal${wide ? " modal-wide" : ""}`} role="dialog" aria-modal="true" aria-label={title}>
        <div className="modal-head"><h2>{title}</h2></div>
        <div className="modal-body">{children}</div>
        {footer && <div className="modal-foot">{footer}</div>}
      </div>
    </div>
  );
}

export function Tabs<T extends string>({ tabs, value, onChange }: { tabs: { id: T; label: string; count?: number }[]; value: T; onChange: (t: T) => void }) {
  return (
    <div className="tabs" role="tablist">
      {tabs.map((t) => (
        <button key={t.id} role="tab" aria-selected={value === t.id} className={`tab${value === t.id ? " active" : ""}`} onClick={() => onChange(t.id)}>
          {t.label}
          {t.count !== undefined && <span className="tab-count">{t.count}</span>}
        </button>
      ))}
    </div>
  );
}

export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return "never";
  const seconds = (Date.now() - new Date(iso).getTime()) / 1000;
  if (Number.isNaN(seconds)) return iso;
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  return `${Math.floor(seconds / 86400)} d ago`;
}

export function duration(from: string, to?: string | null): string {
  const ms = (to ? new Date(to).getTime() : Date.now()) - new Date(from).getTime();
  if (Number.isNaN(ms) || ms < 0) return "";
  const s = Math.floor(ms / 1000);
  return s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}
