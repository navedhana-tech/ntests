import { useState } from "react";
import { Link, useSearchParams } from "react-router";
import { api, type LicenceOut, type S } from "../api";
import { Badge, Dialog, Empty, ErrorBanner, dateOnly, useLoad } from "../components/ui";
import { adminAccess, useSession } from "../session";

export function LicenceState({ l }: { l: LicenceOut }) {
  const days = Math.ceil((new Date(l.expires_at).getTime() - Date.now()) / 86400000);
  if (l.state === "active") return days <= 14 ? <Badge tone="warn" dot>Ends in {days} d</Badge> : <Badge tone="pass" dot>Active</Badge>;
  if (l.state === "revoked") return <Badge tone="fail" dot>Revoked</Badge>;
  return <Badge dot>{l.state === "expired" ? "Expired" : "Scheduled"}</Badge>;
}

export function NewLicenceDialog({ open, orgId, onClose, onDone }: { open: boolean; orgId?: string; onClose: () => void; onDone: () => void }) {
  const [form, setForm] = useState<S["NewLicence"]>({ org_id: orgId ?? "", plan: "team", seats: 5, days: 365 });
  const orgs = useLoad(() => (open && !orgId ? api.orgs() : Promise.resolve([])), [open, orgId]);
  return (
    <Dialog open={open} title="Issue a licence" submit="Issue" onClose={onClose} onSubmit={async () => { await api.createLicence({ ...form, org_id: orgId ?? form.org_id }); onDone(); }}>
      {!orgId && <label className="field">Org<select required value={form.org_id} onChange={(e) => setForm({ ...form, org_id: e.target.value })}>
        <option value="" disabled>Pick an org</option>{orgs.data?.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
      </select></label>}
      <label className="field">Plan<select value={form.plan} onChange={(e) => setForm({ ...form, plan: e.target.value as S["NewLicence"]["plan"] })}>
        <option value="trial">Trial</option><option value="team">Team</option><option value="enterprise">Enterprise</option>
      </select></label>
      <div className="row">
        <label className="field">Seats<input type="number" min={1} required value={form.seats} onChange={(e) => setForm({ ...form, seats: Number(e.target.value) })} /></label>
        <label className="field">Days<input type="number" min={1} max={3660} required value={form.days} onChange={(e) => setForm({ ...form, days: Number(e.target.value) })} /></label>
      </div>
      <p className="small muted">PCs pick it up at their next config check, within 15 minutes when online.</p>
    </Dialog>
  );
}

export function Licences() {
  const { me } = useSession();
  const platform = me ? adminAccess(me).platform : false;
  const [params, setParams] = useSearchParams();
  const state = (params.get("state") as "all" | "active" | "ending") ?? "all";
  const { data, error, reload } = useLoad(() => api.licences(state), [state]);
  const [issuing, setIssuing] = useState(false);
  const [editing, setEditing] = useState<LicenceOut>();
  const [revoking, setRevoking] = useState<LicenceOut>();
  const [patch, setPatch] = useState<{ seats: number; extend_days: number }>({ seats: 1, extend_days: 0 });
  return (
    <div className="page">
      <div className="page-head"><h1>Licences</h1><span className="grow" />{platform && <button className="btn btn-primary" onClick={() => setIssuing(true)}>Issue licence</button>}</div>
      <div className="filters">
        <select aria-label="Show" value={state} onChange={(e) => setParams({ state: e.target.value })}>
          <option value="all">All</option><option value="active">Active</option><option value="ending">Ending in 14 days</option>
        </select>
      </div>
      <ErrorBanner text={error} />
      {data && (data.length === 0 ? <Empty>No licences here.</Empty> : (
        <table className="table">
          <thead><tr><th>Org</th><th>Plan</th><th>State</th><th className="num">Seats used</th><th>Starts</th><th>Ends</th>{platform && <th />}</tr></thead>
          <tbody>{data.map((l) => (
            <tr key={l.id}>
              <td><Link to={`/orgs/${l.org_id}`}>{l.org_name}</Link></td><td>{l.plan}</td><td><LicenceState l={l} /></td>
              <td className="num">{l.seats_used} / {l.seats}</td><td>{dateOnly(l.starts_at)}</td><td>{dateOnly(l.expires_at)}</td>
              {platform && <td className="actions">{l.state !== "revoked" && <>
                <button className="btn btn-small" onClick={() => { setPatch({ seats: l.seats, extend_days: 0 }); setEditing(l); }}>Change</button>
                <button className="btn btn-small btn-ghost" onClick={() => setRevoking(l)}>Revoke</button>
              </>}</td>}
            </tr>
          ))}</tbody>
        </table>
      ))}
      <NewLicenceDialog open={issuing} onClose={() => setIssuing(false)} onDone={reload} />
      <Dialog open={!!editing} title={`Change ${editing?.org_name}'s licence`} submit="Save" onClose={() => setEditing(undefined)}
        onSubmit={async () => { if (editing) { await api.updateLicence(editing.id, { seats: patch.seats, extend_days: patch.extend_days || null }); reload(); } }}>
        <div className="row">
          <label className="field">Seats<input type="number" min={1} value={patch.seats} onChange={(e) => setPatch({ ...patch, seats: Number(e.target.value) })} /></label>
          <label className="field">Add days<input type="number" min={0} max={3660} value={patch.extend_days} onChange={(e) => setPatch({ ...patch, extend_days: Number(e.target.value) })} /></label>
        </div>
      </Dialog>
      <Dialog open={!!revoking} title={`Revoke ${revoking?.org_name}'s licence?`} submit="Revoke" danger onClose={() => setRevoking(undefined)}
        onSubmit={async () => { if (revoking) { await api.revokeLicence(revoking.id); reload(); } }}>
        <p className="small">Online PCs lose paid features at their next config check. A PC that stays offline keeps its last copy until it expires (at most 30 days) plus the 14-day offline grace. A revoked licence can't be restored; issue a new one instead.</p>
      </Dialog>
    </div>
  );
}
