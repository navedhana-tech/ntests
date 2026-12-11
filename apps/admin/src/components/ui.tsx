import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { WarningCircle } from "@phosphor-icons/react";
import { ApiError } from "../api";

/** Loads data for a page; `reload` runs it again after a change. */
export function useLoad<T>(load: () => Promise<T>, deps: unknown[]): { data: T | undefined; error: string | undefined; reload: () => void } {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<string>();
  const [tick, setTick] = useState(0);
  const run = useCallback(load, deps);
  useEffect(() => {
    let live = true;
    run().then((d) => { if (live) { setData(d); setError(undefined); } }, (e: unknown) => { if (live) setError(errorText(e)); });
    return () => { live = false; };
  }, [run, tick]);
  return { data, error, reload: () => setTick((t) => t + 1) };
}

export function errorText(e: unknown): string {
  return e instanceof ApiError ? e.message : e instanceof Error ? e.message : String(e);
}

export function ErrorBanner({ text }: { text?: string }) {
  if (!text) return null;
  return <div className="banner banner-fail" role="alert"><WarningCircle size={16} weight="bold" style={{ flex: "none", marginTop: 1 }} />{text}</div>;
}

const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
const dtf = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const df = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });

/** "5 minutes ago", with the exact time on hover. */
export function Ago({ at, none = "Never" }: { at?: string | null; none?: string }) {
  if (!at) return <span className="muted">{none}</span>;
  const t = new Date(at);
  const s = (t.getTime() - Date.now()) / 1000;
  const [n, unit] = Math.abs(s) < 60 ? [s, "second"] : Math.abs(s) < 3600 ? [s / 60, "minute"] : Math.abs(s) < 86400 ? [s / 3600, "hour"] : [s / 86400, "day"];
  return <time dateTime={at} title={dtf.format(t)}>{rtf.format(Math.round(n), unit as Intl.RelativeTimeFormatUnit)}</time>;
}

export const dateOnly = (at?: string | null) => (at ? df.format(new Date(at)) : "");
export const dateTime = (at?: string | null) => (at ? dtf.format(new Date(at)) : "");

export function Badge({ tone, children, dot }: { tone?: "pass" | "warn" | "fail" | "accent"; children: ReactNode; dot?: boolean }) {
  return <span className={`badge${tone ? ` badge-${tone}` : ""}`}>{dot && <span className="dot" />}{children}</span>;
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function Stat({ label, value, note }: { label: string; value: ReactNode; note?: ReactNode }) {
  return <div className="stat"><div className="stat-label">{label}</div><div className="stat-value">{value}</div>{note && <div className="stat-note">{note}</div>}</div>;
}

/** A modal with a form. `onSubmit` may throw (its message shows and the dialog stays open) or return false to stay open
 * for a second step. */
export function Dialog({ open, title, children, submit, danger, cancel = true, onClose, onSubmit }: {
  open: boolean; title: string; children: ReactNode; submit: string; danger?: boolean; cancel?: boolean; onClose: () => void; onSubmit: () => Promise<void | boolean> | void | boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) { setError(undefined); d.showModal(); }
    if (!open && d.open) d.close();
  }, [open]);
  return (
    <dialog ref={ref} onClose={onClose} aria-labelledby="dialog-title">
      <form method="dialog" onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        try { if ((await onSubmit()) !== false) onClose(); } catch (err) { setError(errorText(err)); } finally { setBusy(false); }
      }}>
        <h2 id="dialog-title">{title}</h2>
        <ErrorBanner text={error} />
        {children}
        <div className="dialog-actions">
          {cancel && <button type="button" className="btn" onClick={onClose}>Cancel</button>}
          <button type="submit" className={`btn ${danger ? "btn-danger" : "btn-primary"}`} disabled={busy}>{submit}</button>
        </div>
      </form>
    </dialog>
  );
}

/** A read-only field with a Copy button, for invite and reset links shown once. */
export function CopyField({ value }: { value: string }) {
  const [done, setDone] = useState(false);
  return (
    <div className="copy">
      <input readOnly value={value} onFocus={(e) => e.currentTarget.select()} aria-label="Link" />
      <button type="button" className="btn btn-small" onClick={() => navigator.clipboard.writeText(value).then(() => setDone(true))}>{done ? "Copied" : "Copy"}</button>
    </div>
  );
}
