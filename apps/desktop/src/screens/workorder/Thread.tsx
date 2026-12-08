import { useState } from "react";
import { Bug, CheckCircle2, CircleDashed, HelpCircle, Lightbulb, ShieldAlert, ShieldCheck, XCircle } from "lucide-react";
import { api } from "../../api/client";
import type { RunEvent } from "../../api/types";
import { RoleBadge } from "../../components/staff";
import { Badge, Button } from "../../components/ui";
import type { Role } from "../../words";
import { say, type Message } from "./say";

/** A message and who said it: one staff member's work order, or several in a job's combined view. */
export interface Said {
  message: Message;
  agent: string;
}

function time(at: string | undefined): string {
  if (!at) return "";
  const d = new Date(at);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function leadEvent(m: Message): RunEvent {
  return m.type === "flow" ? m.start : m.event;
}

function FlowCard({ start, results }: { start: RunEvent; results: RunEvent[] }) {
  const verdict = results.find((r) => r.verdict)?.verdict;
  const refused = results.some((r) => r.kind === "refused");
  const done = results.length > 0;
  const [icon, label, tone] = refused ? [<ShieldAlert size={14} />, "Held back", "warn"]
    : verdict === "worked" ? [<CheckCircle2 size={14} />, "Worked", "pass"]
    : verdict === "did_not_work" ? [<XCircle size={14} />, "Didn't work", "fail"]
    : verdict === "unclear" ? [<HelpCircle size={14} />, "Unclear", "warn"]
    : [<CircleDashed size={14} />, done ? "Not judged" : "Trying…", "muted"];
  return (
    <div className={`msg-card flow-card tone-edge-${tone}`}>
      <div className="msg-card-head">
        <span className="grow selectable">{start.replay ? (done ? "I checked again" : "I'm checking again") : done ? "I tried" : "I'm trying"}: <strong>{start.text.replace(/^(workflow|flow|case|test case): /i, "")}</strong></span>
        <span className={`badge badge-${tone}`}>{icon}{label}</span>
      </div>
      {results.length > 0 && (
        <ul className="flow-lines">
          {results.map((r, n) => {
            const s = say(r);
            return (
              <li key={n} className={s.tone ? `tone-${s.tone}` : r.kind === "understood" ? "" : "muted"}>
                <span className="selectable">{s.text}</span>
                {s.detail && <div className="msg-detail"><Lightbulb size={12} /> {s.detail}</div>}
              </li>
            );
          })}
        </ul>
      )}
      {start.importance !== undefined && <span className="msg-meta">importance {start.importance} of 5</span>}
    </div>
  );
}

function TicketMessage({ e, onOpenTickets }: { e: RunEvent; onOpenTickets: () => void }) {
  const tone = e.severity === "high" ? "fail" : e.severity === "low" ? "muted" : "warn";
  return (
    <div className="msg-card ticket-msg">
      <div className="msg-card-head">
        <Bug size={14} className={`tone-${tone}`} />
        <span className="grow">I filed a bug ticket</span>
        {e.severity && <Badge tone={tone}>{e.severity}</Badge>}
      </div>
      <strong className="selectable">{e.text}</strong>
      {e.page && <span className="mono small muted">{e.page}</span>}
      {e.evidence && <pre className="evidence selectable">{e.evidence}</pre>}
      <div><Button small kind="ghost" onClick={onOpenTickets}>Open the client's bug tickets</Button></div>
    </div>
  );
}

/** A risky action the staff member waits on: answered here, or it is refused when the time runs out. */
function AskCard({ e, projectId, answered }: { e: RunEvent; projectId: string; answered: boolean }) {
  const [sent, setSent] = useState<boolean>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const answer = (allowed: boolean) => {
    setBusy(true);
    api.answerApproval(projectId, e.id ?? "", allowed).then(() => setSent(allowed), (err) => setError(String(err?.message ?? err))).finally(() => setBusy(false));
  };
  const open = !answered && sent === undefined;
  return (
    <div className={`msg-card ask-card${open ? " ask-open" : ""}`} role={open ? "alert" : undefined}>
      <div className="msg-card-head"><ShieldAlert size={14} className="tone-warn" /> <span className="grow">I need your OK</span></div>
      <p className="selectable">{e.text.replace(/^May the agent /, "May I ")}</p>
      {open && !error && (
        <>
          <div className="ask-actions">
            <Button kind="primary" small busy={busy} onClick={() => answer(true)}>Allow</Button>
            <Button small busy={busy} onClick={() => answer(false)}>Refuse</Button>
          </div>
          <span className="msg-meta">No answer in time means no.</span>
        </>
      )}
      {sent !== undefined && !answered && <span className="msg-meta">You {sent ? "allowed" : "refused"} it. Passing it on…</span>}
      {error && <span className="small tone-fail selectable">{error}</span>}
    </div>
  );
}

function Body({ m, projectId, answeredIds, onOpenTickets }: { m: Message; projectId: string; answeredIds: Set<string>; onOpenTickets: () => void }) {
  switch (m.type) {
    case "flow": return <FlowCard start={m.start} results={m.results} />;
    case "ticket": return <TicketMessage e={m.event} onOpenTickets={onOpenTickets} />;
    case "ask": return <AskCard e={m.event} projectId={projectId} answered={answeredIds.has(m.event.id ?? "")} />;
    case "answered": return <p className="msg-text muted"><ShieldCheck size={13} /> {m.event.text}</p>;
    case "end": return <p className={`msg-text msg-end tone-${m.tone}`}>{m.tone === "pass" ? <CheckCircle2 size={14} /> : <XCircle size={14} />} {m.text}</p>;
    case "visit": case "you": return null;
    case "say": return (
      <>
        <p className={`msg-text selectable${m.quiet ? " muted" : ""}${m.tone ? ` tone-${m.tone}` : ""}`}>{m.text}</p>
        {m.detail && (m.event.kind === "error" ? <pre className="evidence selectable">{m.detail}</pre> : <div className="msg-detail"><Lightbulb size={12} /> {m.detail}</div>)}
      </>
    );
  }
}

/** The conversation: each staff member's messages under their role, a divider per visit, and who is speaking now. */
export function Thread({ said, role, projectId, answeredIds, onOpenTickets, typing }: {
  said: Said[];
  role: (id: string) => Role;
  projectId: string;
  answeredIds: Set<string>;
  onOpenTickets: () => void;
  /** The staff member still working and what they're doing, shown last */
  typing?: { agent: string; text: string; quiet: string };
}) {
  let previous = "";
  return (
    <ol className="thread">
      {said.map(({ message: m, agent }, n) => {
        if (m.type === "visit") {
          previous = "";
          return <li key={n} className="thread-divider"><span>{said.some((s) => s.agent !== agent) ? `${role(agent).title}: ` : ""}{m.text}</span></li>;
        }
        if (m.type === "you") {
          previous = "";
          return (
            <li key={n} className="msg msg-you">
              <div className="msg-body"><span className="msg-you-who">{m.event.by ?? "You"}</span><p className="msg-text selectable">{m.event.text}</p></div>
              <time className="msg-time">{time(m.event.at)}</time>
            </li>
          );
        }
        const first = agent !== previous;
        previous = agent;
        return (
          <li key={n} className={`msg${first ? " msg-first" : ""}`}>
            <div className="msg-who">{first && <RoleBadge role={role(agent)} small />}</div>
            <div className="msg-body"><Body m={m} projectId={projectId} answeredIds={answeredIds} onOpenTickets={onOpenTickets} /></div>
            <time className="msg-time">{time(leadEvent(m).at)}</time>
          </li>
        );
      })}
      {typing && (
        <li className="msg msg-first msg-typing" aria-live="polite">
          <div className="msg-who"><RoleBadge role={role(typing.agent)} small /></div>
          <div className="msg-body"><p className="msg-text muted"><span className="status-dot status-live-dot" aria-hidden="true" /> {typing.text}{typing.quiet && <span className="small"> · {typing.quiet}</span>}</p></div>
          <time className="msg-time" />
        </li>
      )}
    </ol>
  );
}

/** A job's threads as one conversation: by when each message was sent if every agent said, else one after the other. */
export function together(threads: { agent: string; messages: Message[] }[]): Said[] {
  const all = threads.flatMap((t) => t.messages.map((message) => ({ message, agent: t.agent })));
  if (!all.every((s) => leadEvent(s.message).at)) return all;
  const when = (s: Said) => new Date(leadEvent(s.message).at ?? "").getTime();
  return all.map((s, n) => ({ s, n, t: when(s) })).sort((a, b) => a.t - b.t || a.n - b.n).map((x) => x.s);
}
