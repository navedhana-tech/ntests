/**
 * The testing company's words, in one place (docs/desktop/FACTORY-REDESIGN.md): sites are clients, agents are staff
 * with a role, runs are work orders, plans are lines, findings are bug tickets. The API keeps its own names.
 */
import { Briefcase, ClipboardCheck, Code2, Compass, Eye, Gauge, HardHat, Accessibility, AppWindow, Languages, ShieldCheck, Smartphone, Webhook, type LucideIcon } from "lucide-react";

export const WORDS = {
  client: "client",
  clients: "clients",
  Client: "Client",
  Clients: "Clients",
  workOrder: "work order",
  workOrders: "work orders",
  WorkOrder: "Work order",
  WorkOrders: "Work orders",
  line: "line",
  lines: "lines",
  Line: "Line",
  Lines: "Lines",
  ticket: "bug ticket",
  tickets: "bug tickets",
  Ticket: "Bug ticket",
  Tickets: "Bug tickets",
  Team: "Team",
} as const;

export interface Role {
  /** The job title, shown everywhere the agent is named */
  title: string;
  /** The kind of work, which groups the roster */
  desk: string;
  icon: LucideIcon;
  /** What they do, in their own words */
  does: string;
}

/** The Project manager plans the work from a client's requirements (backend manager.py); not an agent you start. */
export const MANAGER: Role = {
  title: "Project manager",
  desk: "Management",
  icon: Briefcase,
  does: "I take the client's requirements, plan who tests what, ask what I need to know, and start the work once you sign the plan off.",
};

/** The staff built into ntests, by agent id. */
export const ROLES: Record<string, Role> = {
  manager: MANAGER,
  learning: {
    title: "Site analyst",
    desk: "Discovery",
    icon: Compass,
    does: "I explore the site, work out what each page is for, try its flows and keep a map of it. I also check each page's accessibility, speed and look.",
  },
  functional: {
    title: "Functional tester",
    desk: "Testing",
    icon: ClipboardCheck,
    does: "I turn what the analyst learned into test cases and run them.",
  },
  api: {
    title: "API tester",
    desk: "Testing",
    icon: Webhook,
    does: "I test the site's API on the server itself: answers, sign-in, bad input, limits and read-back, with no server errors or stack traces.",
  },
  playwright: {
    title: "Automation engineer",
    desk: "Automation",
    icon: Code2,
    does: "I write Playwright tests from the site map, and repair them when the site changes.",
  },
};

/** What roleOf needs of an agent: its id, and what its agent.json says about it. */
export interface Hired {
  id: string;
  name?: string;
  description?: string;
  role?: string;
  desk?: string;
}

/**
 * An agent added from a folder works as a contractor, under the title its agent.json gives it (`role`, else its name).
 * One whose title is an open role's fills it, with that role's desk and icon.
 */
export function roleOf(agent: string | Hired): Role {
  const a = typeof agent === "string" ? { id: agent } : agent;
  if (ROLES[a.id]) return ROLES[a.id];
  const title = a.role?.trim() || SPECIALIST_IDS[a.id] || a.name || a.id;
  const open = openRoleFor(title);
  return { title, desk: a.desk?.trim() || open?.desk || "Contractor", icon: open?.icon ?? HardHat, does: a.description || open?.would || "" };
}

export const openRoleFor = (title: string | undefined) => OPEN_ROLES.find((r) => r.title.toLowerCase() === title?.trim().toLowerCase());

export interface OpenRole {
  title: string;
  desk: string;
  icon: LucideIcon;
  would: string;
  /** What part of it someone on the team already covers, if anyone */
  coveredBy?: string;
}

/** The specialists' roles. A built-in specialist or a hired contractor with the title fills one; one nobody fills is shown honestly as open. */
export const OPEN_ROLES: OpenRole[] = [
  {
    title: "Accessibility auditor",
    desk: "Accessibility",
    icon: Accessibility,
    would: "Audit every page and journey against WCAG, with keyboard and screen reader checks.",
    coveredBy: "The Site analyst runs automatic accessibility checks on each page it reads.",
  },
  {
    title: "Performance analyst",
    desk: "Speed",
    icon: Gauge,
    would: "Measure load and interaction speed under realistic conditions, and find what slows pages down.",
    coveredBy: "The Site analyst flags pages past Google's \"poor\" speed lines.",
  },
  {
    title: "Visual reviewer",
    desk: "Visual",
    icon: Eye,
    would: "Compare every page's look across visits and screen sizes, and judge which changes are bugs.",
    coveredBy: "The Site analyst notices when a kind of page looks different from the visit before.",
  },
  {
    title: "Security reviewer",
    desk: "Security",
    icon: ShieldCheck,
    would: "Look for common web security problems the site shows from the outside, within what you allow.",
  },
  {
    title: "Compatibility tester",
    desk: "Browsers",
    icon: AppWindow,
    would: "Repeat what works in Chrome, Edge, Firefox and Safari, and say which browser breaks what.",
  },
  {
    title: "Mobile web tester",
    desk: "Mobile",
    icon: Smartphone,
    would: "Use every page on a phone and a tablet, and find what doesn't fit, can't be tapped or can't be read.",
  },
  {
    title: "Localization tester",
    desk: "Languages",
    icon: Languages,
    would: "Read every page in each language it offers: missed translations, cut-off text, right to left, local dates and numbers.",
  },
];

/** The built-in specialists' agent ids and their titles (backend agents.py SPECIALISTS), for when only the id is known. */
export const SPECIALIST_IDS: Record<string, string> = {
  accessibility: "Accessibility auditor", speed: "Performance analyst", visual: "Visual reviewer", security: "Security reviewer",
  compatibility: "Compatibility tester", mobile: "Mobile web tester", localization: "Localization tester",
};

/**
 * What a client can be tested on. Only the web works today; the rest are shown as coming so the shape of the app
 * doesn't change when they arrive.
 */
export const PLATFORMS: { id: string; label: string; ready: boolean; hint: string }[] = [
  { id: "web", label: "Web", ready: true, hint: "A website or web app, in Chrome, Edge, Firefox and Safari, on desktop and phone sizes" },
  { id: "android", label: "Android", ready: false, hint: "An Android app on an emulator or a phone" },
  { id: "ios", label: "iOS", ready: false, hint: "An iPhone or iPad app on a simulator or a device" },
  { id: "desktop", label: "Desktop app", ready: false, hint: "A Windows or macOS app" },
];

/** A person's word for each kind of status a staff member can be in. */
export type StaffState = "working" | "waiting_you" | "waiting_line" | "stuck" | "free" | "cant_work" | "off";

export const STAFF_STATES: Record<StaffState, { label: string; tone: string }> = {
  working: { label: "Working", tone: "accent" },
  waiting_you: { label: "Waiting for you", tone: "warn" },
  waiting_line: { label: "Waiting in line", tone: "info" },
  stuck: { label: "Stuck", tone: "fail" },
  free: { label: "Free", tone: "muted" },
  cant_work: { label: "Can't work", tone: "fail" },
  off: { label: "Off duty", tone: "muted" },
};
