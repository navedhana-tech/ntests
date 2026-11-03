// One way to reach the backend: Tauri commands in the desktop app, or `ntests serve` over HTTP when the screens run in
// a browser (pnpm dev). Same command names and arguments either way.

import type {
  ApiError, Finding, Health, Observation, Project, ProjectInput, ProjectSummary, Run, RunDetail, RunOptions, RunUpdate,
  Settings, TriageStatus, Understanding,
} from "./types";

export const inTauri = "__TAURI_INTERNALS__" in window;
const SERVE_URL = (import.meta.env.VITE_NTESTS_URL as string | undefined) ?? "http://127.0.0.1:7450";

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
      headers: { "Content-Type": "application/json", "X-Ntests": "1" },
      body: JSON.stringify(args),
    });
    const body = await response.json();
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
  const source = new EventSource(`${SERVE_URL}/api/events`);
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
  agentReport: (projectId: string) => call<string | null>("agent_report", { projectId }),
  reportMarkdown: (projectId: string) => call<string>("report_markdown", { projectId }),
  exportReport: (projectId: string) => call<string>("export_report", { projectId }),
  dataFolder: () => call<string>("data_folder"),
};
