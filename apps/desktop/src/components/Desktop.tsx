// What a desktop app needs around its screens: theme that follows the system, keyboard shortcuts, a notification
// count, and asking before closing while runs go on.

import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { Bell, Monitor, Moon, Sun } from "lucide-react";
import { desktop } from "../api/client";
import type { ProjectSummary } from "../api/types";
import { Button, Modal } from "./ui";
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
/** The bell keeps the count of what's new; the Inbox is where it's read. */
export function NotificationBell({ unread }: { unread: number }) {
  const navigate = useNavigate();
  return (
    <button className="icon-btn bell" onClick={() => navigate("/inbox")} aria-label={`Inbox, ${unread} new`} title="Inbox">
      <Bell size={15} />
      {unread > 0 && <span className="bell-count">{unread > 9 ? "9+" : unread}</span>}
    </button>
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
