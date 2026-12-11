import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { ShieldCheck } from "../../icons";
import type { Finding, TriageStatus } from "../../api/types";
import { useApp } from "../../components/Shell";
import { RoleBadge, useRole } from "../../components/staff";
import { TICKET_KINDS, TicketCard } from "../../components/TicketCard";
import { Badge, Button, Empty, Modal } from "../../components/ui";
import { BugDetail } from "../../components/BugDetail";

/** A bug ticket and the client it's about. */
export type Ticket = Finding & { projectId: string };

const COLUMNS: { status: TriageStatus; title: string; key: string; hint: string }[] = [
  { status: "open", title: "New", key: "1", hint: "Waiting for your decision" },
  { status: "not_a_bug", title: "Not a bug", key: "2", hint: "The agent misread the site, or it's meant to work so" },
  { status: "fixed", title: "Fixed", key: "3", hint: "A later visit that finds it broken again files it as new" },
];
const BY_KEY: Record<string, TriageStatus> = { "1": "open", "2": "not_a_bug", "3": "fixed" };
const SEVERITY_TONE = { high: "fail", medium: "warn", low: "muted" } as const;
const SEVERITY_ORDER = { high: 0, medium: 1, low: 2 } as const;
const keyOf = (t: Ticket) => `${t.projectId}/${t.id}`;

/**
 * Tickets in three columns, New, Not a bug and Fixed. A card moves by dragging it to a column or, with the card
 * focused, by pressing 1, 2 or 3; Enter opens it with its evidence and a note for your team.
 */
export function Board({ tickets, showClient, onTriage }: {
  tickets: Ticket[];
  /** Every client's tickets, with a client filter; a client's own page leaves it out */
  showClient?: boolean;
  onTriage: (t: Ticket, status: TriageStatus, note: string) => Promise<void>;
}) {
  const { projects } = useApp();
  const navigate = useNavigate();
  const role = useRole();
  const [client, setClient] = useState("");
  const [agent, setAgent] = useState("");
  const [severity, setSeverity] = useState("");
  const [open, setOpen] = useState<string>();
  const [over, setOver] = useState<TriageStatus>();
  const [moved, setMoved] = useState<string>();
  const board = useRef<HTMLDivElement>(null);
  const clientName = (id: string) => projects.find((p) => p.project.id === id)?.project.name ?? "a removed project";

  // A card moved with the keyboard keeps the focus in its new column
  useEffect(() => {
    if (moved) board.current?.querySelector<HTMLElement>(`[data-ticket="${CSS.escape(moved)}"]`)?.focus();
  }, [moved, tickets]);

  const shown = tickets.filter((t) => (!client || t.projectId === client) && (!agent || t.agent === agent) && (!severity || t.severity === severity));
  const agents = [...new Set(tickets.map((t) => t.agent))];
  const clients = [...new Set(tickets.map((t) => t.projectId))].sort((a, b) => clientName(a).localeCompare(clientName(b)));
  const move = async (t: Ticket, status: TriageStatus) => {
    if (t.status === status) return;
    setMoved(keyOf(t));
    await onTriage(t, status, t.note);
  };
  const opened = tickets.find((t) => keyOf(t) === open);

  return (
    <div className="stack">
      <div className="toolbar board-filters">
        <p className="muted grow small">Drag a bug to decide, or focus it and press <kbd>1</kbd> New, <kbd>2</kbd> Not a bug, <kbd>3</kbd> Fixed. <kbd>Enter</kbd> opens it.</p>
        {showClient && clients.length > 1 && (
          <select className="input input-small" value={client} onChange={(e) => setClient(e.target.value)} aria-label="Client">
            <option value="">Every project</option>
            {clients.map((id) => <option key={id} value={id}>{clientName(id)}</option>)}
          </select>
        )}
        {agents.length > 1 && (
          <select className="input input-small" value={agent} onChange={(e) => setAgent(e.target.value)} aria-label="Filed by">
            <option value="">Filed by anyone</option>
            {agents.map((id) => <option key={id} value={id}>{role(id).title}</option>)}
          </select>
        )}
        <select className="input input-small" value={severity} onChange={(e) => setSeverity(e.target.value)} aria-label="Severity">
          <option value="">Any severity</option>
          <option value="high">High</option>
          <option value="medium">Medium</option>
          <option value="low">Low</option>
        </select>
      </div>
      {tickets.length === 0 ? (
        <Empty icon={<ShieldCheck size={28} />} title="No bugs yet">The team files a bug when a flow fails, the site accepts bad input, a page shows errors, or data is wrong.</Empty>
      ) : (
        <div className="board" ref={board}>
          {COLUMNS.map((c) => {
            const cards = shown.filter((t) => t.status === c.status).sort((a, b) => SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity]);
            return (
              <section key={c.status} className={`board-col${over === c.status ? " board-over" : ""}`} aria-label={`${c.title}, ${cards.length} tickets`}
                onDragOver={(e) => {
                  e.preventDefault();
                  setOver(c.status);
                }}
                onDragLeave={(e) => !e.currentTarget.contains(e.relatedTarget as Node) && setOver(undefined)}
                onDrop={(e) => {
                  e.preventDefault();
                  setOver(undefined);
                  const t = tickets.find((x) => keyOf(x) === e.dataTransfer.getData("text/plain"));
                  if (t) move(t, c.status);
                }}>
                <header className="board-head">
                  <strong>{c.title}</strong> <span className="tab-count">{cards.length}</span>
                  <kbd className="board-key" title={`Press ${c.key} on a bug to move it here`}>{c.key}</kbd>
                </header>
                <p className="small muted board-hint">{c.hint}</p>
                <ul className="board-cards">
                  {cards.map((t) => (
                    <li key={keyOf(t)}>
                      <div className={`board-card sev-${t.severity}`} tabIndex={0} draggable data-ticket={keyOf(t)}
                        aria-label={`${t.title}, ${t.severity}, ${c.title}`}
                        onDragStart={(e) => {
                          e.dataTransfer.setData("text/plain", keyOf(t));
                          e.dataTransfer.effectAllowed = "move";
                        }}
                        onClick={() => setOpen(keyOf(t))}
                        onKeyDown={(e) => {
                          if (BY_KEY[e.key]) {
                            e.preventDefault();
                            move(t, BY_KEY[e.key]);
                          } else if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault();
                            setOpen(keyOf(t));
                          }
                        }}>
                        <div className="board-card-top">
                          <Badge tone={SEVERITY_TONE[t.severity]}>{t.severity}</Badge>
                          <span className="small muted truncate">{TICKET_KINDS[t.kind] ?? t.kind}</span>
                        </div>
                        <strong className="board-title">{t.title}</strong>
                        {t.evidence && <span className="board-evidence small muted">{t.evidence.split("\n")[0]}</span>}
                        <div className="board-meta">
                          <RoleBadge role={role(t.agent)} small />
                          {showClient && <span className="small">{clientName(t.projectId)}</span>}
                          {t.page && <span className="mono small muted truncate">{t.page}</span>}
                        </div>
                      </div>
                    </li>
                  ))}
                  {cards.length === 0 && <li className="board-empty small muted">Drop a bug here</li>}
                </ul>
              </section>
            );
          })}
        </div>
      )}
      {opened && (
        <Modal wide title={`Bug on ${clientName(opened.projectId)}`} onClose={() => setOpen(undefined)}
          footer={<Button kind="ghost" onClick={() => navigate(`/p/${opened.projectId}`)}>Open the project</Button>}>
          <TicketCard finding={opened} filedBy={role(opened.agent)} onTriage={async (status, note) => {
            await onTriage(opened, status, note);
            setOpen(undefined);
          }} />
          <BugDetail finding={opened} projectId={opened.projectId} filedBy={role(opened.agent).title} agentId={opened.agent} />
        </Modal>
      )}
    </div>
  );
}
