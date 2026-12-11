// What the Rust backend sends. Mirrors ntests-core's models, camelCase.

export type Environment = "local" | "staging" | "production";

/** A client's test inbox (IMAP) and authenticator secret: the password and the secret stay in the keychain */
export interface TestData {
  imapHost: string;
  imapUser: string;
  imapPort: number;
  hasImapPassword: boolean;
  hasTotpSecret: boolean;
}

export interface Project {
  id: string;
  name: string;
  url: string;
  environment: Environment;
  allowForms: boolean;
  fieldValues: Record<string, string>;
  logins: string[];
  notes: string;
  createdAt: string;
}

export interface ProjectInput {
  name: string;
  url: string;
  environment: Environment;
  allowForms: boolean;
  fieldValues: Record<string, string>;
  notes: string;
}

export interface RunOptions {
  visits: number;
  actions: number;
  headless: boolean;
  allowForms: boolean;
  vision: boolean;
  /** The agent to run; empty or missing is the site learner, which the fields above are for */
  agent?: string;
  /** Another agent's options, by name */
  values?: Record<string, unknown>;
  /** Runs started together share it; empty starts a new group */
  groupId?: string;
  /** The plan that starts it */
  planId?: string;
  /** The steps of its line it starts after; missing: the step before it; empty: at the start */
  after?: number[] | null;
  /** What to work on, sent to the staff member as a hint at start */
  focus?: string;
  /** Files left in the work order's inbox, by name, like assignment.md */
  files?: Record<string, string>;
}

/** Agents run one after another on a project, by hand, from the CLI or on a schedule. */
export interface Plan {
  id: string;
  projectId: string;
  name: string;
  steps: RunOptions[];
  /** "", "hourly", "daily HH:MM" or "weekdays HH:MM" */
  schedule: string;
  stopOnFailure: boolean;
  /** When it ends, the release gate judges its runs; kept in the build history */
  gate?: boolean;
  lastStartedAt: string | null;
  createdAt: string;
  /** Running in the app now; set only when listed */
  running?: boolean;
}

export type RunStatus = "running" | "completed" | "failed" | "stopped" | "interrupted";

export interface Run {
  id: string;
  projectId: string;
  agentId: string;
  groupId: string;
  planId: string;
  status: RunStatus;
  visits: number;
  actions: number;
  headless: boolean;
  allowForms: boolean;
  vision: boolean;
  startedAt: string;
  endedAt: string | null;
  exitCode: number | null;
  pid: number | null;
  logPath: string;
  summary: string;
}

export interface Settings {
  python: string;
  agentDir: string;
  llmUrl: string;
  defaultVisits: number;
  defaultActions: number;
  defaultHeadless: boolean;
  theme: "light" | "dark" | "system";
  disabledAgents: string[];
  /** A stronger model just for the Project manager; empty uses llmUrl */
  managerLlmUrl: string;
}

export type RequirementKind = "functional" | "journey" | "discovery" | "accessibility" | "speed" | "visual" | "security" | "automation" | "api"
  | "compatibility" | "mobile" | "localization";

/** One thing the client wants tested, as the Project manager planned it */
export interface Requirement {
  id: string;
  text: string;
  kind: RequirementKind;
  /** The staff member who takes it; empty: nobody covers it */
  agent: string;
  /** The open role that would cover it, when nobody does, or does only part of it */
  openRole: string;
  partial: boolean;
  passing: string;
  /** What it needs from you: forms, login */
  needs: string[];
  note: string;
  /** After the work: passed, failed, blocked or not_covered; empty until the team reports back */
  status: "" | "passed" | "failed" | "blocked" | "not_covered";
  evidence: Evidence[];
  /** Failed once and was tried again, without asking */
  retested: boolean;
}

/** What a requirement's status rests on: a sentence, and the work order or ticket it came from */
export interface Evidence {
  text: string;
  runId: string;
  findingId: string;
}

export interface Question {
  id: string;
  about: "forms" | "login";
  text: string;
  /** forms: yes or no; login: added or later */
  answer: string;
}

export interface TestPlan {
  id: string;
  projectId: string;
  text: string;
  requirements: Requirement[];
  questions: Question[];
  said: string;
  source: "model" | "rules";
  status: "draft" | "signed_off";
  planId: string;
  groupId: string;
  createdAt: string;
  signedAt: string;
  /** The client report by requirement, in Markdown, once the job is over */
  report: string;
  endedAt: string;
  /** The release gate's verdict on the job's build, like "No-go: build 41", once one was asked for (ntests gate) */
  gate?: string;
  gateReasons?: string[];
}

export interface Check {
  name: string;
  ok: boolean;
  detail: string;
  fix: string;
}

export interface AgentOption {
  name: string;
  label: string;
  kind: "int" | "bool" | "text";
  default: unknown;
  help: string;
  needsConsent: boolean;
}

/** An agent the app can run, from its agent.json, or the built-in site learner. */
export interface Agent {
  id: string;
  name: string;
  description: string;
  version: string;
  command: string[];
  options: AgentOption[];
  needs: string[];
  folder: string;
  builtin: boolean;
  enabled: boolean;
  checks: Check[];
  ready: boolean;
  /** The job title the contractor's agent.json gives it, like "Accessibility auditor"; an open role of that title is filled */
  role: string;
  /** The kind of work it does, which groups the roster */
  desk: string;
}

export interface Health {
  checks: Check[];
  ready: boolean;
  python: string;
  dataDir: string;
}

export interface Overview {
  purpose: string;
  journeys: string[];
  rules: string[];
  questions: string[];
  visits: number;
  pages: number;
  flowsWorked: number;
  flowsBroken: number;
  flowsUnclear: number;
  flowsUntried: number;
  needsLogin: number;
  controlsKnown: number;
  testAccounts: number;
  lastVisit: string | null;
}

export interface ProjectSummary {
  project: Project;
  overview: Overview | null;
  lastRun: Run | null;
  running: Run | null;
  openFindings: number;
}

export type Verdict = "worked" | "did_not_work" | "unclear" | "";

export interface Page {
  page: string;
  purpose: string;
  /** 0 to 1: how often what the agents read of the page held */
  confidence: number;
  flows: number;
}

export interface Flow {
  id: string;
  page: string;
  goal: string;
  importance: number;
  intent: "normal" | "negative";
  verdict: Verdict;
  status: string;
  lastResult: string;
  timesDone: number;
  lastRun: number;
  steps: string[];
  requires: string[];
  produces: string[];
  history: [number, Verdict][];
}

export interface Journey {
  goal: string;
  steps: string[];
  verdict: Verdict;
  failedAt: string;
  timesRun: number;
  lastRun: number;
}

export interface FieldRule {
  field: string;
  rule: string;
  value: string;
}

export interface DataFlow {
  field: string;
  fromPage: string;
  toPage: string;
  seen: number;
}

export interface VisitStats {
  run: number;
  started: string;
  ended: string;
  actions: number;
  newRelationships: number;
  surprises: number;
  llmCalls: number;
  llmSeconds: number;
  llmTokens: number;
}

export interface DataCheck {
  flow: string;
  kind: string;
  passed: boolean;
  detail: string;
  run: number;
}

export interface Change {
  flowId: string;
  goal: string;
  page: string;
  intent: string;
  kind: "broke" | "fixed";
  beforeVisit: number;
  afterVisit: number;
}

export interface Understanding {
  overview: Overview;
  pages: Page[];
  flows: Flow[];
  journeys: Journey[];
  fieldRules: FieldRule[];
  testAccounts: [string, number][];
  dataFlow: DataFlow[];
  visits: VisitStats[];
  dataChecks: DataCheck[];
  changes: Change[];
  /** Each kind of page as the Site analyst last checked it: accessibility, speed and look */
  quality: PageQuality[];
}

export interface PageQuality {
  page: string;
  /** The visit that checked it */
  run: number;
  /** Accessibility rules it fails */
  issues: { rule: string; severity: string; example: string; count: number }[];
  /** Speed measures past Google's "poor" lines */
  slow: string[];
  /** How much its look changed since the visit before, 0 to 1; null when not compared */
  looksChanged: number | null;
}

export interface Observation {
  id: number;
  run: number;
  goal: string;
  intent: string;
  page: string;
  wentTo: string;
  reply: string[];
  tone: string;
  calls: string[];
  verdict: Verdict;
  explanation: string;
  belief: string;
  fields: string[];
}

export type TriageStatus = "open" | "not_a_bug" | "fixed";

export interface Finding {
  id: string;
  kind: string;
  severity: "high" | "medium" | "low";
  title: string;
  page: string;
  evidence: string;
  nextStep: string;
  /** The agent that found it */
  agent: string;
  lastSeenVisit: number;
  /** The learned flow it is about, or "": triaging it tells the site learner (corrections.json) */
  flow: string;
  status: TriageStatus;
  note: string;
}

export interface RunEvent {
  kind: string;
  text: string;
  verdict?: Verdict;
  importance?: number;
  rule?: string;
  replay?: boolean;
  number?: number;
  severity?: "high" | "medium" | "low";
  page?: string;
  evidence?: string;
  nextStep?: string;
  /** For approval_needed: the question to answer */
  id?: string;
  /** When a version 2 agent sent it; older agents' lines carry no time */
  at?: string;
  /** For a hint: who sent it, when not you, like the Project manager */
  by?: string;
  /** For an artifact: the file the agent saved, and what kind (`screenshot`) */
  path?: string;
  artifact?: string;
}

export interface RunDetail {
  run: Run;
  project: Project;
  lines: string[];
  events: RunEvent[];
  /** The runs started with it, itself included, one per agent */
  group: Run[];
  /** The plan that started it, whose later steps show as waiting */
  plan: Plan | null;
}

export type RunUpdate =
  | { type: "Line"; runId: string; line: string; event: RunEvent | null }
  | { type: "Ended"; run: Run }
  | { type: "PlanEnded"; planId: string; groupId: string; ok: boolean; summary: string };

export interface ApiError {
  code: string;
  message: string;
}

export interface AppNotification {
  id: number;
  at: string;
  tone: "pass" | "fail" | "info";
  title: string;
  body: string;
  projectId: string | null;
  runId: string | null;
  read: boolean;
}

export interface About {
  version: string;
  dataDir: string;
  os: string;
}

export interface DiskUse {
  dataDir: string;
  totalBytes: number;
  runLogsBytes: number;
  runLogs: number;
  sites: [string, number][];
}

/** The release gate's decision on one build (backend gate.py Verdict), newest first from release_gates */
export type ReleaseCall = "go" | "go_with_risks" | "no_go";
export interface GateItem {
  id: string;
  title: string;
  status: "passed" | "failed" | "blocked" | "flaky" | "not_covered" | "inconclusive";
  priority: string;
  kind: string;
  detail: string;
  source: string;
}
export interface GateTicket {
  id: string;
  title: string;
  severity: "critical" | "high" | "medium" | "low";
  status: string;
  kind: string;
  detail: string;
  priority: string;
}
export interface ReleaseVerdict {
  projectId: string;
  build: string;
  verdict: ReleaseCall;
  reasons: string[];
  risks: string[];
  notCovered: string[];
  items: GateItem[];
  tickets: GateTicket[];
  flakyRate: number;
  comparedWith: string;
  sources: string[];
  at: string;
}

/** The release gate's word on one build (backend/ntests/gate.py) */
export interface BuildVerdict {
  projectId: string;
  build: string;
  verdict: "go" | "go_with_risks" | "no_go" | string;
  reasons: string[];
  risks: string[];
  flakyRate: number;
  comparedWith: string;
  at: string;
}

/** A case that failed and then passed on its clean re-run, and what the owner decided: quarantined counts as a risk only */
export interface FlakyCase {
  title: string;
  decision: "pending" | "quarantined" | "kept";
  note: string;
  at: string;
}

/** A screenshot the visual reviewer found changed, waiting for a person's call (outside.py). Pictures are data URLs. */
export interface BaselineChange { key: string; viewport: string; page: string; change: number; build: string; at: string; approved: string | null; candidate: string | null; }

export interface SentIssue { url: string; key: string; at: string; }

/** Where a project's bugs go; the token stays in the keychain. */
export interface IssueTracker { kind: "" | "github" | "jira"; repo: string; site: string; projectKey: string; email: string; hasToken: boolean; sent: Record<string, SentIssue>; }

export interface RoleResult { role: string; runId: string; status?: string; at?: string; pages: string[]; worked: number; broke: number; bugs: number; }

/** Each role's login fields, and what its latest run signed in as it reached. */
export interface Roles { roles: Record<string, string[]>; results: RoleResult[]; }

/** The app's ntests server account (backend/ntests/account.py, status()). */
export interface AccountStatus {
  server: string;
  signedIn: boolean;
  deviceId: string | null;
  orgId: string | null;
  licence: { state: "none" | "active" | "grace" | "expired"; plan: string | null; seats?: number | null; features: string[]; until: string | null };
  resultsSync: boolean;
  updateChannel: string | null;
  lastSync: string | null;
  lastError: string | null;
  signedOut: string | null;
  pending: { userCode: string; verificationUri: string; interval: number } | null;
}

export interface SignInStart { userCode: string; verificationUri: string; expiresIn: number; interval: number }
