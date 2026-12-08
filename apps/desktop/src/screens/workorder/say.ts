/**
 * What a staff member's events mean, said the way they'd tell you: first person, plain words, one message per thing
 * that happened. Every kind of event the backend reads has a sentence here; a kind from a contractor that isn't known
 * yet still shows its own text, so nothing an agent says is dropped. Only `output` (raw lines, in the raw log) is left out.
 */
import type { RunEvent } from "../../api/types";

/** One message in the thread. A flow keeps what happened while it was tried under it, as one card. */
export type Message =
  | { type: "say"; event: RunEvent; text: string; tone?: Tone; detail?: string; quiet?: boolean }
  | { type: "flow"; start: RunEvent; results: RunEvent[] }
  | { type: "ticket"; event: RunEvent }
  | { type: "ask"; event: RunEvent }
  | { type: "answered"; event: RunEvent }
  /** What you told the staff member while they worked */
  | { type: "you"; event: RunEvent }
  | { type: "visit"; event: RunEvent; text: string }
  | { type: "end"; event: RunEvent; text: string; tone: Tone };

export type Tone = "pass" | "fail" | "warn" | "info" | "muted";

/** What a flow's own lines are: they belong under it while it is being tried. */
const UNDER_A_FLOW = ["flow_result", "understood", "refused", "surprise", "error"];

/** "cold: Sign in" as people say it: an experiment's kind is the agent's word for why it runs the flow now. */
export function plainExperiment(text: string): string {
  const [kind, ...rest] = text.split(": ");
  const why: Record<string, string> = { cold: "in a fresh visit", confirm: "again, to confirm what it needs", setup: "first, to set up the next one" };
  return why[kind] ? `${rest.join(": ")} (${why[kind]})` : text;
}

function splitOnce(text: string, by: string): [string, string] {
  const at = text.indexOf(by);
  return at < 0 ? ["", text] : [text.slice(0, at), text.slice(at + by.length)];
}

/** One event as a sentence, for every event that isn't a flow, a ticket or a question. */
export function say(e: RunEvent): Extract<Message, { type: "say" }> {
  const m = (text: string, more: Partial<Extract<Message, { type: "say" }>> = {}) => ({ type: "say" as const, event: e, text, ...more });
  switch (e.kind) {
    case "page_opened": return m(`I'm opening a page I haven't seen yet: ${e.text}`, { quiet: true });
    case "page_understood": {
      const [route, purpose] = splitOnce(e.text, ": ");
      return m(route ? `I read ${route}. ${purpose}` : `I read a page. ${purpose}`);
    }
    case "understood": return m(`I think: ${e.text}`, { detail: e.rule ? `Rule I learned: ${e.rule}` : undefined });
    case "refused": {
      const [what, why] = splitOnce(e.text, ": ");
      return m(what ? `I didn't use ${what}: the safety rules refuse it (${why}).` : `I didn't do that: the safety rules refuse it. ${why}`, { tone: "warn" });
    }
    case "surprise": return m(`That behaved differently from before: ${e.text.replace(/component:\w+:/g, "").replace(/::/g, ":")}`, { tone: "warn" });
    case "experiment": return m(`I'm testing a guess: ${plainExperiment(e.text)}`);
    case "journey": {
      const [stage, rest] = splitOnce(e.text, ": ");
      const said: Record<string, string> = {
        planned: `I've planned a journey: ${rest}`,
        step: `Next step of the journey: ${rest}`,
        worked: `The whole journey worked: ${rest}`,
        "did not work": `The journey didn't work end to end: ${rest}`,
      };
      return m(said[stage] ?? `Journey: ${e.text}`, { tone: stage === "worked" ? "pass" : stage === "did not work" ? "fail" : undefined });
    }
    case "overview": return m(`Here's what I think the site is: ${e.text}`);
    case "model": return m(e.text, { quiet: true });
    case "error": return e.text.startsWith("Traceback")
      ? m("Something went wrong in my own code. The raw log has the details.", { tone: "fail", detail: e.text })
      : m(`That step went wrong: ${e.text}`, { tone: "fail" });
    case "summary": return m(e.text, { quiet: true });
    case "note": return m(e.text);
    case "flow_result": return m(e.text, e.verdict ? { tone: e.verdict === "worked" ? "pass" : e.verdict === "did_not_work" ? "fail" : "warn" } : {});
    default: return m(e.text || e.kind);
  }
}

/** The learner names the folder it saved to, which means nothing to a person; other agents say what they did. */
function endOf(e: RunEvent): Extract<Message, { type: "end" }> {
  if (e.kind === "fatal") return { type: "end", event: e, text: `I had to stop: ${e.text}`, tone: "fail" };
  const text = e.text.includes("website_knowledge") ? "I'm done, and I've saved what I learned. It shows on the client's page." : e.text ? `Done. ${e.text}` : "Done.";
  return { type: "end", event: e, text, tone: "pass" };
}

/** A run's events as the thread of messages it reads as. */
export function thread(events: RunEvent[]): Message[] {
  const out: Message[] = [];
  let flow: Extract<Message, { type: "flow" }> | null = null;
  for (const e of events) {
    if (e.kind === "output" || e.kind === "artifact") continue;
    if (e.kind === "flow_started") {
      flow = { type: "flow", start: e, results: [] };
      out.push(flow);
      continue;
    }
    if (flow && UNDER_A_FLOW.includes(e.kind)) {
      flow.results.push(e);
      continue;
    }
    // A note about retrying a failed flow belongs to the flow it introduces, so the flow stays open across it
    if (e.kind !== "note" || !e.text.startsWith("Trying a failed flow")) flow = null;
    if (e.kind === "visit") out.push({ type: "visit", event: e, text: visitText(e) });
    else if (e.kind === "finding") out.push({ type: "ticket", event: e });
    else if (e.kind === "approval_needed") out.push({ type: "ask", event: e });
    else if (e.kind === "approval_answered") out.push({ type: "answered", event: e });
    else if (e.kind === "hint") out.push({ type: "you", event: e });
    else if (e.kind === "done" || e.kind === "fatal") out.push(endOf(e));
    else out.push(say(e));
  }
  return out;
}

function visitText(e: RunEvent): string {
  const [, number, url] = /^Visit (\d+) to (.+)$/.exec(e.text) ?? [];
  return number ? `I'm starting visit ${number} on ${url}` : e.text;
}

/** What the staff member is doing right now, from their latest event, for the status line while they work. */
export function nowDoing(e: RunEvent | undefined): string {
  if (!e) return "Getting started";
  switch (e.kind) {
    case "visit": return `${visitText(e)}`;
    case "page_opened": return `Opening ${e.text}`;
    case "page_understood": return "Read a page; deciding what to try";
    case "flow_started": return `${e.replay ? "Checking again" : "Trying"}: ${e.text}`;
    case "flow_result": return "Judging what happened";
    case "understood": return "Working out what it means; choosing the next step";
    case "model": return e.text;
    case "overview": return "Writing down what the site is";
    case "experiment": return `Testing a guess: ${plainExperiment(e.text)}`;
    case "journey": return `Journey ${e.text}`;
    case "note": return e.text;
    case "refused": return "Refused an action for safety; choosing another";
    case "finding": return `Filing a bug ticket: ${e.text}`;
    case "approval_needed": return "Waiting for your OK";
    default: return "Working";
  }
}
