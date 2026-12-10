import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { NavLink, Outlet, useNavigate } from "react-router";
import { Bug, ClipboardList, Factory, Home as HomeIcon, Inbox as InboxIcon, LayoutGrid, ListOrdered, Search, Settings as SettingsIcon, Users, type LucideIcon } from "../icons";
import { VIEWS, useViewAsState, type ViewAs } from "./viewAs";
import { Guide } from "./Guide";
import { ChevronDown, HelpCircle } from "../icons";
import { api, onRunUpdate } from "../api/client";
import type { Health, ProjectSummary } from "../api/types";
import { atAGlance, useLive, type Live } from "../screens/floor/live";
import { NewProjectModal } from "../screens/NewProject";
import { CloseGuard, NotificationBell, ShortcutsHelp, ThemeButton, WindowButtons, windowBar, useShortcuts, useTheme } from "./Desktop";
import { Palette } from "./Palette";

interface Toast {
  id: number;
  text: string;
  tone: "info" | "pass" | "fail";
}

interface AppContext {
  projects: ProjectSummary[];
  reloadProjects: () => void;
  /** undefined while checking, null when the backend does not answer */
  health: Health | null | undefined;
  reloadHealth: () => void;
  toast: (text: string, tone?: Toast["tone"]) => void;
  openNewProject: () => void;
  /** Who is working on what right now and what waits on you: the Floor, the Inbox and the counts */
  live: Live;
  /** Who is looking, which decides what each screen leads with */
  viewAs: ViewAs;
  setViewAs: (v: ViewAs) => void;
}

interface NavEntry { to: string; label: string; icon: LucideIcon; end?: boolean; count?: boolean }
const NAV: Record<string, NavEntry> = {
  home: { to: "/", label: "Home", icon: HomeIcon, end: true },
  inbox: { to: "/inbox", label: "Inbox", icon: InboxIcon, count: true },
  clients: { to: "/clients", label: "Projects", icon: LayoutGrid },
  projects: { to: "/clients", label: "Your projects", icon: LayoutGrid },
  bugs: { to: "/tickets", label: "Bugs", icon: Bug },
  office: { to: "/floor", label: "Live office", icon: Factory },
  team: { to: "/team", label: "Team", icon: Users },
  pipelines: { to: "/lines", label: "Pipelines", icon: ListOrdered },
  runs: { to: "/runs", label: "Test runs", icon: ClipboardList },
};
/** Each kind of user's menu, most used first; anything left out is still a click away from the screens that link to it. */
const MENU: Record<ViewAs, string[][]> = {
  client: [["home", "projects", "bugs"], ["team"]],
  manager: [["home", "inbox", "clients", "bugs"], ["office", "team", "pipelines", "runs"]],
  developer: [["home", "inbox", "bugs", "runs"], ["clients", "pipelines", "team", "office"]],
};

/** Who is looking: changes what the app leads with. */
/** Who is looking, as a small menu in the title bar. */
function ViewSwitch({ value, onChange }: { value: ViewAs; onChange: (v: ViewAs) => void }) {
  return (
    <label className="view-switch" title={VIEWS[value].wants}>
      <span className="sr-only">View as</span>
      <select value={value} onChange={(e) => onChange(e.target.value as ViewAs)}>
        {(Object.keys(VIEWS) as ViewAs[]).map((v) => <option key={v} value={v}>{VIEWS[v].label}</option>)}
      </select>
      <ChevronDown size={12} />
    </label>
  );
}

const Ctx = createContext<AppContext | null>(null);

export function useApp(): AppContext {
  const value = useContext(Ctx);
  if (!value) throw new Error("useApp outside Shell");
  return value;
}

export function Logo({ size = 22 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true">
      <rect width="32" height="32" rx="9" style={{ fill: "var(--accent)" }} />
      <path d="M10 23v-9.5a4.5 4.5 0 0 1 9 0V23" fill="none" style={{ stroke: "var(--accent-ink)" }} strokeWidth="3.2" strokeLinecap="round" />
    </svg>
  );
}

export function Shell() {
  const navigate = useNavigate();
  const theme = useTheme();
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const [guideOpen, setGuideOpen] = useState(() => !localStorage.getItem("ntests.guideSeen"));
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [health, setHealth] = useState<Health | null>();
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [newProject, setNewProject] = useState(false);
  const [backendDown, setBackendDown] = useState("");
  const projectsRef = useRef(projects);
  projectsRef.current = projects;

  const reloadProjects = useCallback(() => {
    api.listProjects().then((p) => {
      setProjects(p);
      setBackendDown("");
    }).catch((e) => setBackendDown(e.message));
  }, []);
  const reloadHealth = useCallback(() => {
    api.health().then(setHealth).catch(() => setHealth(null));
  }, []);
  const toast = useCallback((text: string, tone: Toast["tone"] = "info") => {
    const id = Date.now() + Math.random();
    setToasts((t) => [...t, { id, text, tone }]);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 5000);
  }, []);

  useEffect(() => {
    reloadProjects();
    reloadHealth();
    const timer = setInterval(reloadHealth, 30000);
    // A run ending anywhere changes what the sidebar shows
    const stop = onRunUpdate((u) => {
      if (u.type === "Ended") {
        reloadProjects();
        const name = projectsRef.current.find((p) => p.project.id === u.run.projectId)?.project.name ?? "A test run";
        toast(`${name}: ${u.run.summary || u.run.status}`, u.run.status === "completed" ? "pass" : "fail");
      }
    });
    return () => {
      clearInterval(timer);
      stop();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useShortcuts(projects, { palette: () => setPaletteOpen(true), newProject: () => setNewProject(true), help: () => setHelpOpen(true) });
  const live = useLive(projects);
  const waiting = atAGlance(live.needs).length;
  const model = health?.checks.find((c) => c.name === "Model");
  const [viewAs, setViewAs] = useViewAsState();
  const value: AppContext = { projects, reloadProjects, health, reloadHealth, toast, openNewProject: () => setNewProject(true), live, viewAs, setViewAs };

  return (
    <Ctx.Provider value={value}>
      <div className="app">
        <header className="titlebar pywebview-drag-region" onDoubleClick={(e) => e.target === e.currentTarget && windowBar.toggleMaximize()}>
          <div className="titlebar-left pywebview-drag-region">
            <Logo size={16} />
            <ViewSwitch value={viewAs} onChange={setViewAs} />
          </div>
          <button className="search-trigger" onClick={() => setPaletteOpen(true)}>
            <Search size={13} /> <span className="grow">Search projects, screens and actions</span> <kbd>Ctrl K</kbd>
          </button>
          <div className="titlebar-right pywebview-drag-region">
            <button className="icon-btn" onClick={() => setGuideOpen(true)} title="How ntests works" aria-label="How ntests works"><HelpCircle size={16} /></button>
            <NotificationBell unread={live.unread} />
            <ThemeButton choice={theme.choice} cycle={theme.cycle} />
            <WindowButtons />
          </div>
        </header>
        <nav className="rail" aria-label="Main">
          {MENU[viewAs].map((group, g) => (
            <div key={g} className="rail-group">
              {group.map((id) => {
                const n = NAV[id];
                const Icon = n.icon;
                const count = n.count && waiting > 0 ? waiting : 0;
                return (
                  <NavLink key={id} to={n.to} end={n.end} className="rail-item" title={n.label} aria-label={count ? `${n.label}, ${count} waiting on you` : n.label}>
                    <Icon size={24} />
                    {count > 0 && <span className="rail-count" aria-hidden="true">{count}</span>}
                    <span className="rail-tip" aria-hidden="true">{n.label}</span>
                  </NavLink>
                );
              })}
            </div>
          ))}
          <div className="rail-foot">
            <NavLink to="/settings" className="rail-item" title="Settings" aria-label="Settings"><SettingsIcon size={24} /><span className="rail-tip" aria-hidden="true">Settings</span></NavLink>
            <button className="rail-health" onClick={() => navigate("/settings")} title={health === undefined ? "Checking readiness" : !health ? "Backend not answering" : !health.ready ? "The team needs setting up" : model?.ok ? "Team ready, model answering" : "Team ready, model starts with a test run"}
              aria-label="Team readiness">
              <span className={`rail-health-dot ${health === undefined ? "tone-muted" : health?.ready ? (model?.ok ? "tone-pass" : "tone-warn") : "tone-fail"}`} />
            </button>
          </div>
        </nav>
        <main className="main">
          {backendDown && <div className="banner banner-fail selectable">{backendDown}</div>}
          <Outlet />
        </main>
      </div>
      {newProject && (
        <NewProjectModal
          onClose={() => setNewProject(false)}
          onCreated={(p) => {
            setNewProject(false);
            reloadProjects();
            navigate(`/p/${p.id}`);
          }}
        />
      )}
      {paletteOpen && <Palette projects={projects} onClose={() => setPaletteOpen(false)} actions={{ newProject: () => setNewProject(true), toggleTheme: theme.cycle, shortcuts: () => setHelpOpen(true) }} />}
      {helpOpen && <ShortcutsHelp onClose={() => setHelpOpen(false)} />}
      {guideOpen && <Guide viewAs={viewAs} onClose={() => { setGuideOpen(false); localStorage.setItem("ntests.guideSeen", "1"); }} />}
      <CloseGuard />
      <div className="toasts" aria-live="polite">
        {toasts.map((t) => <div key={t.id} className={`toast toast-${t.tone}`}>{t.text}</div>)}
      </div>
    </Ctx.Provider>
  );
}

export function PageHeader({ title, subtitle, actions, children }: { title: ReactNode; subtitle?: ReactNode; actions?: ReactNode; children?: ReactNode }) {
  return (
    <div className="page-header">
      <div className="page-header-row">
        <div className="page-title">
          <h1>{title}</h1>
          {subtitle && <p className="muted">{subtitle}</p>}
        </div>
        {actions && <div className="page-actions">{actions}</div>}
      </div>
      {children}
    </div>
  );
}
