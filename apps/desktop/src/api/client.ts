// One way to reach the backend: Tauri commands in the desktop app, or `ntests serve` over HTTP when the screens run in
// a browser (pnpm dev). Same command names and arguments either way.

import type {
  About, Agent, ApiError, Plan, AppNotification, DiskUse, Finding, Health, Observation, Project, ProjectInput, ProjectSummary, Run, RunDetail, RunOptions, RunUpdate,
  Settings, TriageStatus, Understanding,
} from "./types";

export const inTauri = "__TAURI_INTERNALS__" in window;
const SERVE_URL = (import.meta.env.VITE_NTESTS_URL as string | undefined) ?? "http://127.0.0.1:7450";

/** The token `ntests serve` printed: from the link it printed (?ntests_token=), kept for this tab, or VITE_NTESTS_TOKEN. */
function serveToken(): string {
  const fromLink = new URLSearchParams(location.search).get("ntests_token");
  try {
    if (fromLink) {
      sessionStorage.setItem("ntests_token", fromLink);
      history.replaceState(null, "", location.pathname + location.hash); // keep it out of the address bar and history
    }
    return fromLink ?? sessionStorage.getItem("ntests_token") ?? (import.meta.env.VITE_NTESTS_TOKEN as string | undefined) ?? "";
  } catch {
    return fromLink ?? (import.meta.env.VITE_NTESTS_TOKEN as string | undefined) ?? "";
  }
}
const SERVE_TOKEN = inTauri ? "" : serveToken();

export class BackendError extends Error {
  code: string;
  constructor(e: ApiError) {
    super(e.message);
    this.code = e.code;
  }
}

function toError(e: unknown): BackendError {
  if (e instanceof BackendError) return e;
  if (e && typeof e === "object" && "message" in e) return new BackendError({ code: String((e as ApiError).code ?? "internal"), message: String((e as ApiError).message) });
  return new BackendError({ code: "unreachable", message: String(e) });
}

async function call<T>(command: string, args: Record<string, unknown> = {}): Promise<T> {
  try {
    if (inTauri) {
      const { invoke } = await import("@tauri-apps/api/core");
      return await invoke<T>(command, args);
    }
    const response = await fetch(`${SERVE_URL}/api/${command}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Ntests": SERVE_TOKEN },
      body: JSON.stringify(args),
    });
    const body = await response.json();
    if (response.status === 401) {
      throw new BackendError({ code: "unauthorized", message: "The ntests backend needs its token. Open the link ntests serve printed (it ends in ?ntests_token=...)." });
    }
    if (body.error) throw new BackendError(body.error);
    return body.ok as T;
  } catch (e) {
    if (e instanceof TypeError) {
      throw new BackendError({ code: "unreachable", message: `The ntests backend is not answering at ${SERVE_URL}. Start it with: ntests serve --allow-origin ${location.origin}` });
    }
    throw toError(e);
  }
}

/** Hears every run's printed lines and its end. Returns a function that stops listening. */
export function onRunUpdate(handler: (update: RunUpdate) => void): () => void {
  if (inTauri) {
    let stop: (() => void) | undefined;
    let cancelled = false;
    import("@tauri-apps/api/event").then(({ listen }) =>
      listen<RunUpdate>("run-update", (e) => handler(e.payload)).then((unlisten) => {
        if (cancelled) unlisten();
        else stop = unlisten;
      }),
    );
    return () => {
      cancelled = true;
      stop?.();
    };
  }
  const source = new EventSource(`${SERVE_URL}/api/events?token=${encodeURIComponent(SERVE_TOKEN)}`);
  source.onmessage = (e) => handler(JSON.parse(e.data));
  return () => source.close();
}

export const api = {
  health: () => call<Health>("health"),
  startModel: (vision = false) => call<void>("start_model", { vision }),
  getSettings: () => call<Settings>("get_settings"),
  saveSettings: (settings: Settings) => call<Settings>("save_settings", { settings }),
  listProjects: () => call<ProjectSummary[]>("list_projects"),
  getProject: (id: string) => call<Project>("get_project", { id }),
  createProject: (input: ProjectInput) => call<Project>("create_project", { input }),
  updateProject: (id: string, input: ProjectInput) => call<Project>("update_project", { id, input }),
  deleteProject: (id: string, forgetSite: boolean) => call<void>("delete_project", { id, forgetSite }),
  saveLogin: (projectId: string, keyword: string, value: string) => call<Project>("save_login", { projectId, keyword, value }),
  removeLogin: (projectId: string, keyword: string) => call<Project>("remove_login", { projectId, keyword }),
  startRun: (projectId: string, options: RunOptions) => call<Run>("start_run", { projectId, options }),
  stopRun: (runId: string) => call<Run>("stop_run", { runId }),
  listRuns: (projectId?: string, limit = 100) => call<Run[]>("list_runs", { projectId, limit }),
  getRun: (runId: string) => call<RunDetail>("get_run", { runId }),
  understanding: (projectId: string) => call<Understanding | null>("understanding", { projectId }),
  observations: (projectId: string, limit = 50, offset = 0) => call<Observation[]>("observations", { projectId, limit, offset }),
  listFindings: (projectId: string) => call<Finding[]>("list_findings", { projectId }),
  triageFinding: (projectId: string, findingId: string, status: TriageStatus, note = "") =>
    call<void>("triage_finding", { projectId, findingId, status, note }),
  answerApproval: (projectId: string, id: string, allowed: boolean) => call<void>("answer_approval", { projectId, id, allowed }),
  agentReport: (projectId: string) => call<string | null>("agent_report", { projectId }),
  reportMarkdown: (projectId: string) => call<string>("report_markdown", { projectId }),
  exportReport: (projectId: string) => call<string>("export_report", { projectId }),
  dataFolder: () => call<string>("data_folder"),
  notifications: (limit = 50) => call<AppNotification[]>("notifications", { limit }),
  markNotificationsRead: () => call<void>("mark_notifications_read"),
  clearNotifications: () => call<void>("clear_notifications"),
  about: () => call<About>("about"),
  diskUse: () => call<DiskUse>("disk_use"),
  deleteOldLogs: (days: number) => call<number>("delete_old_logs", { days }),
  diagnostics: () => call<string>("diagnostics"),
  exportProjects: () => call<string>("export_projects"),
  importProjects: (text: string) => call<number>("import_projects", { text }),
  listAgents: (quick = false) => call<Agent[]>("list_agents", { quick }),
  setAgentEnabled: (id: string, enabled: boolean) => call<Agent[]>("set_agent_enabled", { id, enabled }),
  agentsFolder: () => call<string>("agents_folder"),
  listPlans: (projectId: string) => call<Plan[]>("list_plans", { projectId }),
  savePlan: (plan: Plan) => call<Plan>("save_plan", { plan }),
  deletePlan: (id: string) => call<void>("delete_plan", { id }),
  runPlan: (id: string) => call<Run>("run_plan", { id }),
};

/** The desktop window: quitting, hiding to the tray, and the close button pressed while runs go on. */
export const desktop = {
  quit: (stopRuns: boolean) => (inTauri ? call<void>("quit_app", { stopRuns }) : Promise.resolve()),
  hideToTray: () => (inTauri ? call<void>("hide_to_tray") : Promise.resolve()),
  onCloseRequested(handler: (running: number) => void): () => void {
    if (!inTauri) return () => {};
    let stop: (() => void) | undefined;
    import("@tauri-apps/api/event").then(({ listen }) => listen<number>("close-requested", (e) => handler(e.payload)).then((u) => (stop = u)));
    return () => stop?.();
  },
  /** Saves text where the user picks, or downloads it in a browser. Returns where, or null if cancelled. */
  async saveText(name: string, text: string): Promise<string | null> {
    if (inTauri) {
      const { save } = await import("@tauri-apps/plugin-dialog");
      const path = await save({ defaultPath: name, filters: [{ name: "File", extensions: [name.split(".").pop() ?? "txt"] }] });
      if (!path) return null;
      await call<void>("save_text", { path, text });
      return path;
    }
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
    link.download = name;
    link.click();
    URL.revokeObjectURL(link.href);
    return name;
  },
  /** A JSON file the user picks, as text, or null if cancelled. */
  async openJson(): Promise<string | null> {
    if (inTauri) {
      const { open } = await import("@tauri-apps/plugin-dialog");
      const path = await open({ multiple: false, filters: [{ name: "ntests projects", extensions: ["json"] }] });
      return typeof path === "string" ? call<string>("read_text", { path }) : null;
    }
    return new Promise((resolve) => {
      const input = document.createElement("input");
      input.type = "file";
      input.accept = ".json,application/json";
      input.onchange = () => (input.files?.[0] ? input.files[0].text().then(resolve) : resolve(null));
      input.click();
    });
  },
  async openFolder(path: string) {
    if (inTauri) {
      // Revealing is in the opener plugin's default permissions; opening any path is not
      const { revealItemInDir } = await import("@tauri-apps/plugin-opener");
      await revealItemInDir(path);
    }
  },
};
