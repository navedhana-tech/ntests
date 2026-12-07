// What a desktop app needs around its screens: theme that follows the system, keyboard shortcuts, a notification
// center, and asking before closing while runs go on.

import { useCallback, useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router";
import { Bell, CheckCheck, Monitor, Moon, Sun, Trash2 } from "lucide-react";
import { api, desktop, onRunUpdate } from "../api/client";
import type { AppNotification, ProjectSummary } from "../api/types";
import { Button, Modal, timeAgo } from "./ui";
import { SHORTCUTS } from "./Palette";

export type ThemeChoice = "system" | "light" | "dark";

function read(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null; // private mode: nothing is remembered
  }
}

/** Light, dark, or whatever the system uses, followed live when it changes. Remembered on this computer only. */
export function useTheme() {
  const [choice, setChoice] = useState<ThemeChoice>(() => (read("ntests-theme") as ThemeChoice) ?? "system");
  useEffect(() => {
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const apply = () => {
      document.documentElement.dataset.theme = choice === "system" ? (media.matches ? "dark" : "light") : choice;
    };
    apply();
    media.addEventListener("change", apply);
    try {
      localStorage.setItem("ntests-theme", choice);
    } catch {
      /* not remembered */
    }
    return () => media.removeEventListener("change", apply);
  }, [choice]);
  const next: Record<ThemeChoice, ThemeChoice> = { system: "light", light: "dark", dark: "system" };
  return { choice, setChoice, cycle: () => setChoice((c) => next[c]) };
}

export function ThemeButton({ choice, cycle }: { choice: ThemeChoice; cycle: () => void }) {
  const icon = { system: <Monitor size={15} />, light: <Sun size={15} />, dark: <Moon size={15} /> }[choice];
  return (
    <button className="icon-btn" onClick={cycle} title={`Theme: ${choice}. Click to change.`} aria-label={`Theme: ${choice}`}>
      {icon}
    </button>
  );
}

/** Ctrl+K, Ctrl+N, Ctrl+, and Ctrl+1..9 anywhere; ? when not typing. */
export function useShortcuts(projects: ProjectSummary[], actions: { palette: () => void; newProject: () => void; help: () => void }) {
  const navigate = useNavigate();
  const latest = useRef({ projects, actions });
  latest.current = { projects, actions };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const typing = e.target instanceof HTMLElement && (e.target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName));
      const mod = e.ctrlKey || e.metaKey;
      const { projects: list, actions: act } = latest.current;
      if (mod && e.key.toLowerCase() === "k") {
        e.preventDefault();
        act.palette();
      } else if (mod && e.key.toLowerCase() === "n") {
        e.preventDefault();
        act.newProject();
      } else if (mod && e.key === ",") {
        e.preventDefault();
        navigate("/settings");
      } else if (mod && /^[1-9]$/.test(e.key) && list[Number(e.key) - 1]) {
        e.preventDefault();
        navigate(`/p/${list[Number(e.key) - 1].project.id}`);
      } else if (!typing && !mod && e.key === "?") {
        act.help();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [navigate]);
}

export function ShortcutsHelp({ onClose }: { onClose: () => void }) {
  return (
    <Modal title="Keyboard shortcuts" onClose={onClose} footer={<Button onClick={onClose}>Close</Button>}>
      <table className="shortcuts">
        <tbody>
          {SHORTCUTS.map(([keys, what]) => (
            <tr key={keys}><td><kbd>{keys}</kbd></td><td>{what}</td></tr>
          ))}
        </tbody>
      </table>
    </Modal>
  );
}

/** The bell: what happened while you were elsewhere, kept by the backend so it survives a restart. */
export function NotificationBell() {
  const navigate = useNavigate();
  const location = useLocation();
  const [items, setItems] = useState<AppNotification[]>([]);
  const [open, setOpen] = useState(false);
  const panel = useRef<HTMLDivElement>(null);
  const load = useCallback(() => {
    api.notifications(50).then(setItems).catch(() => {});
  }, []);
  useEffect(() => {
    load();
    return onRunUpdate((u) => u.type === "Ended" && setTimeout(load, 300));
  }, [load]);
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => panel.current && !panel.current.contains(e.target as Node) && setOpen(false);
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("mousedown", away);
    window.addEventListener("keydown", esc);
    return () => {
      window.removeEventListener("mousedown", away);
      window.removeEventListener("keydown", esc);
    };
  }, [open]);
  // Going to another screen closes the panel, as clicking anywhere else does
  useEffect(() => setOpen(false), [location.pathname, location.search]);
  const unread = items.filter((n) => !n.read).length;
  const toggle = () => {
    setOpen((o) => !o);
    if (!open && unread) api.markNotificationsRead().then(() => setTimeout(load, 1500)).catch(() => {});
  };
  return (
    <div className="bell" ref={panel}>
      <button className="icon-btn" onClick={toggle} aria-label={`Notifications, ${unread} unread`} aria-expanded={open} title="Notifications">
        <Bell size={15} />
        {unread > 0 && <span className="bell-count">{unread > 9 ? "9+" : unread}</span>}
      </button>
      {open && (
        <div className="bell-panel" role="dialog" aria-label="Notifications">
          <div className="bell-head">
            <strong>Notifications</strong>
            <span className="grow" />
            {items.length > 0 && (
              <Button small kind="ghost" onClick={() => api.clearNotifications().then(load)}><Trash2 size={13} /> Clear</Button>
            )}
          </div>
          {items.length === 0 ? <p className="muted pad small"><CheckCheck size={14} /> Nothing yet. Work orders that end and regressions show here.</p> : (
            <ul className="bell-list">
              {items.map((n) => (
                <li key={n.id}>
                  <button
                    className={`bell-item tone-border-${n.tone}${n.read ? "" : " unread"}`}
                    onClick={() => {
                      setOpen(false);
                      if (n.runId) navigate(`/runs/${n.runId}`);
                      else if (n.projectId) navigate(`/p/${n.projectId}`);
                    }}
                  >
                    <span className="bell-title">{n.title}</span>
                    {n.body && <span className="bell-body">{n.body}</span>}
                    <span className="muted small">{timeAgo(n.at)}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

/** Closing the window while agents run: stop them and quit, or keep them going in the tray. */
export function CloseGuard() {
  const [running, setRunning] = useState(0);
  const [busy, setBusy] = useState(false);
  useEffect(() => desktop.onCloseRequested(setRunning), []);
  if (!running) return null;
  return (
    <Modal
      title={running === 1 ? "The team is still working" : `${running} work orders are going on`}
      onClose={() => setRunning(0)}
      footer={
        <>
          <Button kind="ghost" onClick={() => setRunning(0)}>Cancel</Button>
          <Button kind="danger" busy={busy} onClick={() => { setBusy(true); desktop.quit(true); }}>Stop the work and quit</Button>
          <Button kind="primary" onClick={() => { setRunning(0); desktop.hideToTray(); }}>Keep working in the tray</Button>
        </>
      }
    >
      <p>Quitting stops the team mid-job. What they learned so far is kept. Or let them carry on: the ntests icon in the tray brings this window back, and you'll get a notification when they finish.</p>
    </Modal>
  );
}
