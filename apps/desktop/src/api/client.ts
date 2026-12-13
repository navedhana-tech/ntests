// The one way to reach the backend: its commands over HTTP. The desktop app (python -m ntests.desktop) serves these
// screens and the commands from one address and opens its window with a link carrying the token; `ntests serve` does the
// same for the screens in a browser (pnpm dev). Desktop-only actions go through the window's bridge (`desktop` below).

import type { AccountStatus, SignInStart, BaselineChange, IssueTracker, Roles, SentIssue, About, Agent, ApiError, Plan, AppNotification, DiskUse, Finding, Health, Observation, Project, ProjectInput, ProjectSummary, Run, RunDetail, RunOptions, RunUpdate, Settings, TriageStatus, Understanding, TestPlan, TestData, ReleaseVerdict, FlakyCase } from "./types";

/** What the desktop window offers the screens (backend/ntests/desktop.py), as pywebview gives it. */
interface Bridge {
  quit(stopRuns: boolean): Promise<void>;
  hide_to_tray(): Promise<void>;
  save_text(name: string, text: string): Promise<string | null>;
  open_json(): Promise<string | null>;
  open_folder(path: string): Promise<void>;
  open_url(url: string): Promise<void>;
  minimize(): Promise<void>;
  toggle_maximize(): Promise<boolean>;
  close(): Promise<void>;
  bounds(): Promise<{ x: number; y: number; width: number; height: number; maximized: boolean }>;
  set_bounds(x: number, y: number, width: number, height: number): Promise<void>;
}

/** Whether these screens are in the desktop window, which says so in the link it opens them with. */
export const inDesktop = fromLink("ntests_desktop", undefined) === "1";

/** The desktop window's bridge, or undefined in a browser. */
export function bridge(): Bridge | undefined {
  return (window as unknown as { pywebview?: { api?: Bridge } }).pywebview?.api;
}

/** A value the link that opened this tab carried (?ntests_token=, ?ntests_url=), kept for this tab, or a build setting. */
function fromLink(name: string, fallback: string | undefined): string | undefined {
  const params = new URLSearchParams(location.search);
  const given = params.get(name);
  try {
    if (given) {
      sessionStorage.setItem(name, given);
      params.delete(name);
      const rest = params.toString();
      history.replaceState(null, "", location.pathname + (rest ? `?${rest}` : "") + location.hash); // out of the address bar and history
    }
    return given ?? sessionStorage.getItem(name) ?? fallback;
  } catch {
    return given ?? fallback;
  }
}

const SERVE_URL = fromLink("ntests_url", import.meta.env.VITE_NTESTS_URL as string | undefined) ?? "http://127.0.0.1:7450";
const SERVE_TOKEN = fromLink("ntests_token", import.meta.env.VITE_NTESTS_TOKEN as string | undefined) ?? "";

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
  const source = new EventSource(`${SERVE_URL}/api/events?token=${encodeURIComponent(SERVE_TOKEN)}`);
  source.onmessage = (e) => handler(JSON.parse(e.data));
  return () => source.close();
}

export const api = {
  accountStatus: () => call<AccountStatus>("account_status"),
  accountStartSignIn: (server: string) => call<SignInStart>("account_start_sign_in", { server }),
  accountFinishSignIn: () => call<{ status: "pending" | "signed_in" | "denied" | "expired" | "none" }>("account_finish_sign_in"),
  accountCancelSignIn: () => call<void>("account_cancel_sign_in"),
  accountSync: () => call<AccountStatus>("account_sync"),
  accountSignOut: () => call<AccountStatus>("account_sign_out"),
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
  getTestData: (projectId: string) => call<TestData>("test_data", { projectId }),
  /** Sets what is given; an empty password or secret removes it */
  saveTestData: (projectId: string, data: { imapHost?: string; imapUser?: string; imapPort?: number; imapPassword?: string; totpSecret?: string }) =>
    call<TestData>("save_test_data", { projectId, ...data }),
  startRun: (projectId: string, options: RunOptions) => call<Run>("start_run", { projectId, options }),
  stopRun: (runId: string) => call<Run>("stop_run", { runId }),
  /** Carries on a run that ended early, as a new run in its group */
  resumeRun: (runId: string) => call<Run>("resume_run", { runId }),
  /** Flaky cases the gate found, by item id, with the owner's decision on each */
  quarantine: (projectId: string) => call<Record<string, FlakyCase>>("quarantine", { projectId }),
  decideQuarantine: (projectId: string, itemId: string, decision: FlakyCase["decision"]) =>
    call<Record<string, FlakyCase>>("decide_quarantine", { projectId, itemId, decision }),
  /** The Project manager's draft test plan from a client's requirements; asks the model, so it can take a minute */
  planTests: (projectId: string, text: string) => call<TestPlan>("plan_tests", { projectId, text }),
  getTestPlan: (projectId: string) => call<TestPlan | null>("get_test_plan", { projectId }),
  updateTestPlan: (testPlan: TestPlan) => call<TestPlan>("update_test_plan", { testPlan }),
  /** Your go: the plan's staff start, in order, as a line */
  signOff: (id: string) => call<TestPlan>("sign_off", { id }),
  /** Your words to the staff member doing a work order, read from their next step */
  sendHint: (runId: string, text: string) => call<void>("send_hint", { runId, text }),
  /** A picture the run's agent saved, like its latest page, as a data URL */
  artifact: (runId: string, path: string) => call<string>("artifact", { runId, path }),
  listRuns: (projectId?: string, limit = 100) => call<Run[]>("list_runs", { projectId, limit }),
  getRun: (runId: string) => call<RunDetail>("get_run", { runId }),
  understanding: (projectId: string) => call<Understanding | null>("understanding", { projectId }),
  observations: (projectId: string, limit = 50, offset = 0) => call<Observation[]>("observations", { projectId, limit, offset }),
  listFindings: (projectId: string) => call<Finding[]>("list_findings", { projectId }),
  triageFinding: (projectId: string, findingId: string, status: TriageStatus, note = "") =>
    call<void>("triage_finding", { projectId, findingId, status, note }),
  answerApproval: (projectId: string, id: string, allowed: boolean) => call<void>("answer_approval", { projectId, id, allowed }),
  agentReport: (projectId: string) => call<string | null>("agent_report", { projectId }),
  /** The release gate's verdicts on a client's builds, newest first (made by `ntests gate`) */
  releaseGates: (projectId: string) => call<ReleaseVerdict[]>("release_gates", { projectId }),
  /** The release gate's verdict on a build, from the run named (tagged with the build); kept in the build history */
  baselines: (projectId: string) => call<BaselineChange[]>("baselines", { projectId }),
  decideBaseline: (projectId: string, key: string, allowed: boolean, by: string) => call<null>("decide_baseline", { projectId, key, allowed, note: by }),
  issueTracker: (projectId: string) => call<IssueTracker>("issue_tracker", { projectId }),
  saveIssueTracker: (projectId: string, t: { kind: string; repo?: string; site?: string; projectKey?: string; email?: string; token?: string }) =>
    call<IssueTracker>("save_issue_tracker", { projectId, kind: t.kind, repo: t.repo ?? "", site: t.site ?? "", projectKey: t.projectKey ?? "", email: t.email ?? "", ...(t.token ? { value: t.token } : {}) }),
  sendIssue: (projectId: string, findingId: string, title: string, body: string, severity: string) =>
    call<SentIssue>("send_issue", { projectId, findingId, note: title, text: body, status: severity }),
  roles: (projectId: string) => call<Roles>("roles", { projectId }),
  saveRoleLogin: (projectId: string, role: string, keyword: string, value: string) => call<Record<string, string[]>>("save_role_login", { projectId, role, keyword, value }),
  removeRole: (projectId: string, role: string) => call<Record<string, string[]>>("remove_role", { projectId, role }),
  judgeBuild: (projectId: string, build: string, runId: string) => call<ReleaseVerdict>("judge_build", { projectId, build, runId }),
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
  /** Opens a web page in the person's own browser; in a browser tab, a new tab. */
  openUrl: (url: string) => bridge()?.open_url(url) ?? Promise.resolve(void window.open(url, "_blank", "noopener")),
  quit: (stopRuns: boolean) => bridge()?.quit(stopRuns) ?? Promise.resolve(),
  hideToTray: () => bridge()?.hide_to_tray() ?? Promise.resolve(),
  /** The window says so with an event when its close button is pressed while runs go on. */
  onCloseRequested(handler: (running: number) => void): () => void {
    const heard = (e: Event) => handler((e as CustomEvent<number>).detail);
    window.addEventListener("ntests-close-requested", heard);
    return () => window.removeEventListener("ntests-close-requested", heard);
  },
  /** Saves text where the user picks, or downloads it in a browser. Returns where, or null if cancelled. */
  async saveText(name: string, text: string): Promise<string | null> {
    const window = bridge();
    if (window) return window.save_text(name, text);
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
    link.download = name;
    link.click();
    URL.revokeObjectURL(link.href);
    return name;
  },
  /** A JSON file the user picks, as text, or null if cancelled. */
  async openJson(): Promise<string | null> {
    const window = bridge();
    if (window) return window.open_json();
    return new Promise((resolve) => {
      const input = document.createElement("input");
      input.type = "file";
      input.accept = ".json,application/json";
      input.onchange = () => (input.files?.[0] ? input.files[0].text().then(resolve) : resolve(null));
      input.click();
    });
  },
  async openFolder(path: string) {
    await bridge()?.open_folder(path);
  },
};
