import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { NavLink, Outlet, useNavigate } from "react-router";
import { Activity, Bot, Circle, FolderPlus, History, LayoutGrid, Search, Settings as SettingsIcon } from "lucide-react";
import { api, inTauri, onRunUpdate } from "../api/client";
import type { Health, ProjectSummary } from "../api/types";
import { NewProjectModal } from "../screens/NewProject";
import { CloseGuard, NotificationBell, ShortcutsHelp, ThemeButton, useShortcuts, useTheme } from "./Desktop";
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
      <rect width="32" height="32" rx="8" fill="#C8F04A" />
      <path d="M9 23V9l7 9" fill="none" stroke="#11140A" strokeWidth="3.2" strokeLinecap="round" strokeLinejoin="round" />
      <path d="m16 18 7-9v14" fill="none" stroke="#11140A" strokeWidth="3.2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function WindowButtons() {
  if (!inTauri) return null;
  const [maximized, setMaximized] = useState(false);

  useEffect(() => {
    let unlisten: (() => void) | undefined;
    let mounted = true;
    (async () => {
      try {
        const { getCurrentWindow } = await import("@tauri-apps/api/window");
        const win = getCurrentWindow();
        const isMax = await win.isMaximized();
        if (mounted) setMaximized(isMax);
        unlisten = await win.onResized(async () => {
          if (mounted) {
            setMaximized(await win.isMaximized());
          }
        });
      } catch {
        // Ignored outside Tauri runtime
      }
    })();
    return () => {
      mounted = false;
      if (unlisten) unlisten();
    };
  }, []);

  const act = async (what: "minimize" | "toggleMaximize" | "close") => {
    try {
      const { getCurrentWindow } = await import("@tauri-apps/api/window");
      const win = getCurrentWindow();
      await win[what]();
      if (what === "toggleMaximize") {
        setTimeout(async () => {
          setMaximized(await win.isMaximized());
        }, 50);
      }
    } catch (e) {
      console.error(e);
    }
  };

  return (
    <div className="window-buttons">
      <button aria-label="Minimize" onClick={() => act("minimize")} title="Minimize">
        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
          <path d="M 0 5.5 H 10" stroke="currentColor" strokeWidth="1" />
        </svg>
      </button>
      <button
        aria-label={maximized ? "Restore Down" : "Maximize"}
        onClick={() => act("toggleMaximize")}
        title={maximized ? "Restore Down" : "Maximize"}
      >
        {maximized ? (
          <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
            <path d="M 2.5 2.5 V 0.5 H 9.5 V 7.5 H 7.5" fill="none" stroke="currentColor" strokeWidth="1" />
            <rect x="0.5" y="2.5" width="7" height="7" fill="none" stroke="currentColor" strokeWidth="1" />
          </svg>
        ) : (
          <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
            <rect x="0.5" y="0.5" width="9" height="9" fill="none" stroke="currentColor" strokeWidth="1" />
          </svg>
        )}
      </button>
      <button aria-label="Close" className="close" onClick={() => act("close")} title="Close">
        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
          <path d="M 0.5 0.5 L 9.5 9.5 M 9.5 0.5 L 0.5 9.5" fill="none" stroke="currentColor" strokeWidth="1" />
        </svg>
      </button>
    </div>
  );
}

function projectDot(p: ProjectSummary): { tone: string; label: string } {
  if (p.running) return { tone: "info", label: "Running now" };
  if (!p.overview) return { tone: "muted", label: "Not visited yet" };
  if (p.overview.flowsBroken > 0 || p.openFindings > 0) return { tone: "fail", label: `${p.openFindings} open findings` };
  return { tone: "pass", label: "No open findings" };
}

export function Shell() {
  const navigate = useNavigate();
  const theme = useTheme();
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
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
        const name = projectsRef.current.find((p) => p.project.id === u.run.projectId)?.project.name ?? "A run";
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
  const model = health?.checks.find((c) => c.name === "Model");
  const value: AppContext = { projects, reloadProjects, health, reloadHealth, toast, openNewProject: () => setNewProject(true) };

  return (
    <Ctx.Provider value={value}>
      <div className="app">
        <header className="titlebar" data-tauri-drag-region>
          <Logo />
          <span className="brand" data-tauri-drag-region>ntests</span>
          <button className="search-trigger" onClick={() => setPaletteOpen(true)}>
            <Search size={14} /> <span className="grow">Go to a project, screen or action</span> <kbd>Ctrl K</kbd>
          </button>
          <div className="titlebar-right">
            <NotificationBell />
            <ThemeButton choice={theme.choice} cycle={theme.cycle} />
            <WindowButtons />
          </div>
        </header>
        <nav className="sidebar" aria-label="Main">
          <NavLink to="/" end className="nav-item"><LayoutGrid size={16} /> Projects</NavLink>
          <NavLink to="/runs" className="nav-item"><History size={16} /> Runs</NavLink>
          <NavLink to="/agents" className="nav-item"><Bot size={16} /> Agents</NavLink>
          <div className="nav-section">
            <span>Projects</span>
            <button className="icon-btn" title="New project" aria-label="New project" onClick={() => setNewProject(true)}><FolderPlus size={15} /></button>
          </div>
          <div className="nav-projects">
            {projects.length === 0 && <p className="nav-empty">No projects yet.</p>}
            {projects.map((p) => {
              const dot = projectDot(p);
              return (
                <NavLink key={p.project.id} to={`/p/${p.project.id}`} className="nav-item nav-project" title={dot.label}>
                  {p.running ? <Activity size={13} className={`tone-${dot.tone} pulse`} /> : <Circle size={9} className={`dot tone-${dot.tone}`} fill="currentColor" />}
                  <span className="truncate">{p.project.name}</span>
                </NavLink>
              );
            })}
          </div>
          <div className="sidebar-foot">
            <NavLink to="/settings" className="nav-item"><SettingsIcon size={16} /> Settings</NavLink>
            <button className="health-line" onClick={() => navigate("/settings")} title={model?.detail}>
              <Circle size={8} fill="currentColor" className={health === undefined ? "tone-muted" : health?.ready ? (model?.ok ? "tone-pass" : "tone-warn") : "tone-fail"} />
              {health === undefined ? "Checking readiness" : !health ? "Backend not answering" : !health.ready ? "Setup needed" : model?.ok ? "Ready, model answering" : "Ready, model will start with a run"}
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
