import { useEffect, useState, type ReactNode } from "react";
import { api } from "../api/client";
import { roleOf, STAFF_STATES, type Role, type StaffState } from "../words";

/** The light that says what a staff member is doing: a colour, and always the word too. */
export function StatusLight({ state, label }: { state: StaffState; label?: string }) {
  const s = STAFF_STATES[state];
  return (
    <span className={`status-light status-${s.tone}${state === "working" ? " status-live" : ""}`}>
      <span className="status-dot" aria-hidden="true" />
      {label ?? s.label}
    </span>
  );
}

/** A staff member's role: its desk's icon and job title, and that it is an AI agent. */
export function RoleBadge({ role, small }: { role: Role; small?: boolean }) {
  const Icon = role.icon;
  return (
    <span className={`role-badge${small ? " role-badge-small" : ""}`} title={`${role.title}, ${role.desk} (AI agent)`}>
      <span className="role-icon" aria-hidden="true"><Icon size={small ? 12 : 16} /></span>
      <span className="role-title">{role.title}</span>
    </span>
  );
}

/** One staff member: who they are, what state they're in, and what the screen adds below. */
export function StaffCard({ role, state, stateLabel, tags, children, dim }: {
  role: Role;
  state: StaffState;
  stateLabel?: string;
  tags?: ReactNode;
  children?: ReactNode;
  dim?: boolean;
}) {
  return (
    <div className={`card staff-card${dim ? " staff-dim" : ""}`}>
      <div className="staff-head">
        <RoleBadge role={role} />
        <StatusLight state={state} label={stateLabel} />
      </div>
      <div className="staff-meta">
        <span className="ai-label">AI agent</span>
        <span>{role.desk}</span>
        {tags}
      </div>
      {children}
    </div>
  );
}

let roles: Promise<Record<string, Role>> | null = null;

/**
 * A staff member's role from an agent id, for work orders and tickets. Asked once per app start, so contractors get
 * their own names; an unknown id shows as itself.
 */
export function useRole(): (id: string) => Role {
  const [known, setKnown] = useState<Record<string, Role>>({});
  useEffect(() => {
    roles ??= api.listAgents(true)
      .then((all) => Object.fromEntries(all.map((a) => [a.id, roleOf(a.id, a.name, a.description)])))
      .catch(() => ((roles = null), {}));
    roles.then(setKnown);
  }, []);
  return (id: string) => known[id] ?? roleOf(id);
}
