import { useState } from "react";
import { CheckCircle2 } from "lucide-react";
import type { Finding, TriageStatus } from "../api/types";
import type { Role } from "../words";
import { RoleBadge } from "./staff";
import { Badge, Button } from "./ui";

export const TICKET_KINDS: Record<string, string> = {
  regression: "Regression",
  broken_flow: "Flow did not work",
  accepted_bad_input: "Accepted bad input",
  page_error: "Page or request error",
  data_check: "Wrong data",
  broken_journey: "Journey broke",
  changed_behaviour: "Changed behaviour",
  accessibility: "Accessibility",
  slow_page: "Slow page",
  looks_different: "Looks different",
  reported: "Reported",
};

const SEVERITY_TONE = { high: "fail", medium: "warn", low: "muted" } as const;

const STATUS = {
  open: { label: "New", tone: "info" },
  not_a_bug: { label: "Not a bug", tone: "muted" },
  fixed: { label: "Fixed", tone: "pass" },
} as const;

/** A bug ticket: a header strip like paperwork (number, who filed it, status), then the evidence and your decision. */
export function TicketCard({ finding, filedBy, onTriage }: { finding: Finding; filedBy: Role; onTriage: (status: TriageStatus, note: string) => Promise<void> }) {
  const [note, setNote] = useState(finding.note);
  const [busy, setBusy] = useState<TriageStatus | null>(null);
  const status = STATUS[finding.status] ?? STATUS.open;
  const act = async (next: TriageStatus) => {
    setBusy(next);
    await onTriage(next, note);
    setBusy(null);
  };
  return (
    <article className={`card ticket${finding.status !== "open" ? " ticket-closed" : ""}`}>
      <header className="ticket-strip">
        <span className="ticket-number mono" title={finding.id}>#{finding.id.slice(-6).toUpperCase()}</span>
        <span className="muted small">filed by</span>
        <RoleBadge role={filedBy} small />
        <span className="grow" />
        {finding.lastSeenVisit > 0 && <span className="muted small">seen on visit {finding.lastSeenVisit}</span>}
        <Badge tone={status.tone}>{status.label}</Badge>
      </header>
      <div className="card-row">
        <Badge tone={SEVERITY_TONE[finding.severity]}>{finding.severity}</Badge>
        <Badge>{TICKET_KINDS[finding.kind] ?? finding.kind}</Badge>
        {finding.page && <span className="mono small muted">{finding.page}</span>}
      </div>
      <h3 className="selectable">{finding.title}</h3>
      {finding.evidence && <pre className="evidence selectable">{finding.evidence}</pre>}
      <p className="small"><span className="muted">To confirm:</span> {finding.nextStep}</p>
      <div className="card-foot">
        <input className="input input-small grow" placeholder="Note for your team (optional)" value={note} onChange={(e) => setNote(e.target.value)} />
        {finding.status === "open" ? (
          <>
            <Button small onClick={() => act("not_a_bug")} busy={busy === "not_a_bug"}>Not a bug</Button>
            <Button small kind="primary" onClick={() => act("fixed")} busy={busy === "fixed"}><CheckCircle2 size={14} /> Fixed</Button>
          </>
        ) : (
          <Button small kind="ghost" onClick={() => act("open")} busy={busy === "open"}>Reopen</Button>
        )}
      </div>
    </article>
  );
}
