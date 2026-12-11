import { Plus, UserPlus } from "@phosphor-icons/react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { api, ROLE_NAMES, type MemberOut, type Role } from "../api";
import { Ago, CopyField, Dialog, Empty, ErrorBanner, dateOnly, errorText, useLoad } from "../components/ui";
import { adminAccess, useSession } from "../session";
import { LicenceState, NewLicenceDialog } from "./Licences";

export function OrgDetailPage() {
  const { id = "" } = useParams();
  const { me } = useSession();
  const platform = me ? adminAccess(me).platform : false;
  const navigate = useNavigate();
  const { data, error, reload } = useLoad(() => api.org(id), [id]);
  const [actionError, setActionError] = useState<string>();
  const [adding, setAdding] = useState(false);
  const [member, setMember] = useState<{ email: string; name: string; role: Role }>({ email: "", name: "", role: "developer" });
  const [invite, setInvite] = useState<string>();
  const [removing, setRemoving] = useState<MemberOut>();
  const [issuing, setIssuing] = useState(false);
  const [confirm, setConfirm] = useState<"suspend" | "reinstate" | "delete">();

  const act = (f: () => Promise<unknown>) => async () => { setActionError(undefined); try { await f(); reload(); } catch (e) { setActionError(errorText(e)); } };

  if (!data) return <div className="page"><ErrorBanner text={error} /></div>;
  const { org, members, licences } = data;
  return (
    <div className="page">
      <div className="crumb"><Link to="/orgs">Orgs</Link></div>
      <div className="page-head">
        <h1>{org.name}</h1>
        {org.status === "suspended" && <span className="badge badge-fail"><span className="dot" />Suspended</span>}
        <span className="grow" />
        {platform && (org.status === "active"
          ? <button className="btn btn-danger" onClick={() => setConfirm("suspend")}>Suspend org</button>
          : <button className="btn" onClick={() => setConfirm("reinstate")}>Reinstate org</button>)}
        {platform && <button className="btn btn-danger" onClick={() => setConfirm("delete")}>Delete</button>}
      </div>
      <ErrorBanner text={actionError} />
      <dl className="kv">
        <dt>Plan</dt><dd>{org.plan ? `${org.plan}, ${org.members} of ${org.seats} seats used` : "No active licence: the desktop app runs with no paid features"}</dd>
        <dt>Licence ends</dt><dd>{dateOnly(org.licence_ends) || "None"}</dd>
        <dt>Devices</dt><dd><Link to={`/devices?org_id=${org.id}`}>{org.devices} signed in</Link></dd>
        <dt>Run results sync</dt>
        <dd className="row" style={{ alignItems: "center" }}>
          <label style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <input type="checkbox" checked={org.results_sync} style={{ height: "auto" }} onChange={act(() => api.updateOrg(org.id, { results_sync: !org.results_sync }))} />
            {org.results_sync ? "On" : "Off"}
          </label>
          <span className="small muted">When off, PCs in this org send only health and licence checks, never run results. Test logins and evidence never leave the PC either way.</span>
        </dd>
      </dl>

      <section className="section">
        <div className="page-head"><h2 style={{ margin: 0 }}>Members</h2><span className="grow" />
          <button className="btn" onClick={() => { setMember({ email: "", name: "", role: "developer" }); setInvite(undefined); setAdding(true); }}><UserPlus size={14} />Add member</button>
        </div>
        {members.length === 0 ? <Empty>No members yet. Add the org's first admin.</Empty> : (
          <table className="table">
            <thead><tr><th>Name</th><th>Email</th><th>Role</th><th className="num">Devices</th><th>Last sign-in</th><th /></tr></thead>
            <tbody>
              {members.map((m) => (
                <tr key={m.user_id}>
                  <td>{m.name}{m.status !== "active" && <span className="badge badge-fail" style={{ marginLeft: 6 }}>Suspended</span>}</td>
                  <td className="muted">{m.email}</td>
                  <td>
                    <select aria-label={`Role of ${m.email}`} value={m.role} onChange={(e) => act(() => api.changeRole(org.id, m.user_id, e.target.value as Role))()}>
                      {Object.entries(ROLE_NAMES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                    </select>
                  </td>
                  <td className="num">{m.devices}</td>
                  <td><Ago at={m.last_sign_in_at} /></td>
                  <td className="actions"><button className="btn btn-small btn-ghost" onClick={() => setRemoving(m)}>Remove</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="section">
        <div className="page-head"><h2 style={{ margin: 0 }}>Licences</h2><span className="grow" />
          {platform && <button className="btn" onClick={() => setIssuing(true)}><Plus size={14} />Issue licence</button>}
        </div>
        {licences.length === 0 ? <Empty>No licence issued.</Empty> : (
          <table className="table">
            <thead><tr><th>Plan</th><th>State</th><th className="num">Seats</th><th>Starts</th><th>Ends</th><th>Features</th></tr></thead>
            <tbody>{licences.map((l) => (
              <tr key={l.id}><td>{l.plan}</td><td><LicenceState l={l} /></td><td className="num">{l.seats_used} / {l.seats}</td><td>{dateOnly(l.starts_at)}</td><td>{dateOnly(l.expires_at)}</td><td className="small muted">{l.features.join(", ")}</td></tr>
            ))}</tbody>
          </table>
        )}
      </section>

      <Dialog open={adding} title={invite ? "Send this invite link" : `Add a member to ${org.name}`} submit={invite ? "Done" : "Add"} cancel={!invite} onClose={() => { setAdding(false); reload(); }}
        onSubmit={async () => {
          if (invite) return;
          const r = await api.addMember(org.id, member);
          if (r.invite_link) { setInvite(r.invite_link); return false; }
        }}>
        {invite ? <>
          <p className="small">There is no email sending yet, so send this link to them yourself. It works once, for 7 days, and is shown only now.</p>
          <CopyField value={invite} />
        </> : <>
          <label className="field">Email<input type="email" required value={member.email} onChange={(e) => setMember({ ...member, email: e.target.value })} autoFocus /></label>
          <label className="field">Name<input required maxLength={200} value={member.name} onChange={(e) => setMember({ ...member, name: e.target.value })} /></label>
          <label className="field">Role<select value={member.role} onChange={(e) => setMember({ ...member, role: e.target.value as Role })}>
            {Object.entries(ROLE_NAMES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select></label>
        </>}
      </Dialog>

      <Dialog open={!!removing} title={`Remove ${removing?.name}?`} submit="Remove" danger onClose={() => setRemoving(undefined)}
        onSubmit={async () => { if (removing) { await api.removeMember(org.id, removing.user_id); reload(); } }}>
        <p className="small">Their PCs in this org are signed out at once. Their own account stays, and any other orgs they belong to are not touched.</p>
      </Dialog>

      <NewLicenceDialog open={issuing} orgId={org.id} onClose={() => setIssuing(false)} onDone={reload} />

      <Dialog open={!!confirm} title={confirm === "delete" ? `Delete ${org.name}?` : confirm === "suspend" ? `Suspend ${org.name}?` : `Reinstate ${org.name}?`}
        submit={confirm === "delete" ? "Delete forever" : confirm === "suspend" ? "Suspend" : "Reinstate"} danger={confirm !== "reinstate"} onClose={() => setConfirm(undefined)}
        onSubmit={async () => {
          if (confirm === "delete") { await api.deleteOrg(org.id); navigate("/orgs"); return; }
          await api.updateOrg(org.id, { status: confirm === "suspend" ? "suspended" : "active" });
          reload();
        }}>
        <p className="small">{confirm === "delete"
          ? "Its members, licences and device records are deleted. The audit log keeps what happened. This can't be undone."
          : confirm === "suspend" ? "Its PCs stop getting licences and its members can't approve new sign-ins until reinstated. Nothing is deleted." : "Its PCs can renew their licences again."}</p>
      </Dialog>
    </div>
  );
}
