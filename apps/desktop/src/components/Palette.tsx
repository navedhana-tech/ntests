import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useNavigate } from "react-router";
import { Bot, Bug, Factory, FolderPlus, Globe, History, Inbox, Keyboard, LayoutGrid, ListOrdered, Play, Search, Settings, Sun } from "lucide-react";
import type { ProjectSummary } from "../api/types";

export interface Command {
  id: string;
  label: string;
  hint?: string;
  icon: ReactNode;
  run: () => void;
}

/** Ctrl+K: every client, screen and action, found by typing a few letters of it. */
export function Palette({ projects, onClose, actions }: { projects: ProjectSummary[]; onClose: () => void; actions: { newProject: () => void; toggleTheme: () => void; shortcuts: () => void } }) {
  const navigate = useNavigate();
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState(0);
  const list = useRef<HTMLDivElement>(null);
  const go = (path: string) => () => navigate(path);

  const commands = useMemo<Command[]>(() => [
    ...projects.flatMap((p) => [
      { id: `open-${p.project.id}`, label: p.project.name, hint: p.project.url, icon: <Globe size={15} />, run: go(`/p/${p.project.id}`) },
      { id: `findings-${p.project.id}`, label: `${p.project.name}: bug tickets`, hint: `${p.openFindings} new`, icon: <Search size={15} />, run: go(`/p/${p.project.id}?tab=tickets`) },
      { id: `flows-${p.project.id}`, label: `${p.project.name}: flows`, icon: <Search size={15} />, run: go(`/p/${p.project.id}?tab=sitemap&view=flows`) },
      ...(p.running ? [{ id: `watch-${p.project.id}`, label: `${p.project.name}: watch the work order`, icon: <Play size={15} />, run: go(`/runs/${p.running.id}`) }] : []),
    ]),
    { id: "new", label: "New client", hint: "Ctrl+N", icon: <FolderPlus size={15} />, run: actions.newProject },
    { id: "home", label: "Home", hint: "What needs you, for the view you picked", icon: <Factory size={15} />, run: go("/") },
    { id: "floor", label: "Live office", hint: "Who is working on what, right now", icon: <Factory size={15} />, run: go("/floor") },
    { id: "inbox", label: "Inbox", hint: "Approvals, regressions, new tickets", icon: <Inbox size={15} />, run: go("/inbox") },
    { id: "projects", label: "Clients", icon: <LayoutGrid size={15} />, run: go("/clients") },
    { id: "tickets", label: "Bugs", hint: "Every client's bug tickets: New, Not a bug, Fixed", icon: <Bug size={15} />, run: go("/tickets") },
    { id: "lines", label: "Pipelines", hint: "Testers in order, by hand or on a schedule", icon: <ListOrdered size={15} />, run: go("/lines") },
    { id: "runs", label: "Work orders", icon: <History size={15} />, run: go("/runs") },
    { id: "team", label: "Team", hint: "Your testing staff: on or off duty, hire a contractor", icon: <Bot size={15} />, run: go("/team") },
    { id: "settings", label: "Settings", hint: "Ctrl+,", icon: <Settings size={15} />, run: go("/settings") },
    { id: "theme", label: "Switch light and dark", icon: <Sun size={15} />, run: actions.toggleTheme },
    { id: "shortcuts", label: "Keyboard shortcuts", hint: "?", icon: <Keyboard size={15} />, run: actions.shortcuts },
  // eslint-disable-next-line react-hooks/exhaustive-deps
  ], [projects]);

  const shown = useMemo(() => {
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    return commands.filter((c) => words.every((w) => `${c.label} ${c.hint ?? ""}`.toLowerCase().includes(w))).slice(0, 40);
  }, [commands, query]);

  useEffect(() => setSelected(0), [query]);
  useEffect(() => {
    list.current?.querySelector(".palette-item.selected")?.scrollIntoView({ block: "nearest" });
  }, [selected]);

  const choose = (c: Command | undefined) => {
    if (!c) return;
    onClose();
    c.run();
  };

  return (
    <div className="modal-backdrop palette-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="palette" role="dialog" aria-modal="true" aria-label="Go to or do">
        <div className="palette-input">
          <Search size={16} className="muted" />
          <input
            autoFocus
            value={query}
            placeholder="Go to a client, screen or action"
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown") { e.preventDefault(); setSelected((s) => Math.min(s + 1, shown.length - 1)); }
              else if (e.key === "ArrowUp") { e.preventDefault(); setSelected((s) => Math.max(s - 1, 0)); }
              else if (e.key === "Enter") choose(shown[selected]);
              else if (e.key === "Escape") onClose();
            }}
            aria-activedescendant={shown[selected]?.id}
          />
        </div>
        <div className="palette-list" ref={list} role="listbox">
          {shown.length === 0 ? <p className="muted pad">Nothing matches.</p> : shown.map((c, n) => (
            <button key={c.id} id={c.id} role="option" aria-selected={n === selected} className={`palette-item${n === selected ? " selected" : ""}`} onMouseMove={() => setSelected(n)} onClick={() => choose(c)}>
              {c.icon}
              <span className="grow truncate">{c.label}</span>
              {c.hint && <span className="muted small truncate palette-hint">{c.hint}</span>}
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}

export const SHORTCUTS: [string, string][] = [
  ["Ctrl+K", "Go to a client, screen or action"],
  ["Ctrl+N", "New client"],
  ["Ctrl+,", "Settings"],
  ["Ctrl+1 to 9", "Open the first nine clients"],
  ["?", "This list"],
  ["Esc", "Close a dialog"],
];
