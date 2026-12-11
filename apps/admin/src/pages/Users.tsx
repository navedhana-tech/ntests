import { useState } from "react";
import { api, type UserOut } from "../api";
import { Ago, Badge, CopyField, Dialog, Empty, ErrorBanner, dateOnly, errorText, useLoad } from "../components/ui";
import { adminAccess, useSession } from "../session";

export function UsersPage() {
  const { me } = useSession();
  const platform = me ? adminAccess(me).platform : false;
  const [search, setSearch] = useState("");
  const { data, error, reload } = useLoad(() => api.users(search), [search]);
  const [actionError, setActionError] = useState<string>();
  const [link, setLink] = useState<{ user: UserOut; link?: string }>();
  const [suspending, setSuspending] = useState<UserOut>();
  return (
    <div className="page">
      <div className="page-head"><h1>Users</h1></div>
      <div className="filters"><input type="search" placeholder="Search by name or email" value={search} onChange={(e) => setSearch(e.target.value)} aria-label="Search users" /></div>
      <ErrorBanner text={error ?? actionError} />
      {data && (data.length === 0 ? <Empty>No users{search ? " match" : ""}.</Empty> : (
        <table className="table">
          <thead><tr><th>Name</th><th>Email</th><th>Orgs</th><th>Status</th><th>Two-factor</th><th>Last sign-in</th><th>Joined</th>{platform && <th />}</tr></thead>
          <tbody>{data.map((u) => (
            <tr key={u.id}>
              <td>{u.name}{u.platform_admin && <span style={{ marginLeft: 6 }}><Badge tone="accent">Staff</Badge></span>}</td>
              <td className="muted">{u.email}</td>
              <td className="small">{u.orgs.join(", ") || <span className="muted">None</span>}</td>
              <td>{u.status === "active" ? <Badge tone="pass" dot>Active</Badge> : <Badge tone="fail" dot>Suspended</Badge>}</td>
              <td>{u.totp_on ? "On" : <span className="muted">Off</span>}</td>
              <td><Ago at={u.last_sign_in_at} /></td>
              <td className="muted">{dateOnly(u.created_at)}</td>
              {platform && <td className="actions">
                <button className="btn btn-small" onClick={() => setLink({ user: u })}>Reset link</button>
                {u.status === "active"
                  ? u.id !== me?.id && <button className="btn btn-small btn-ghost" onClick={() => setSuspending(u)}>Suspend</button>
                  : <button className="btn btn-small btn-ghost" onClick={async () => { setActionError(undefined); try { await api.updateUser(u.id, { status: "active" }); reload(); } catch (e) { setActionError(errorText(e)); } }}>Reinstate</button>}
              </td>}
            </tr>
          ))}</tbody>
        </table>
      ))}
      <Dialog open={!!link} title={link?.link ? "Send this reset link" : `Make a password reset link for ${link?.user.email}?`} submit={link?.link ? "Done" : "Make link"} cancel={!link?.link} onClose={() => setLink(undefined)}
        onSubmit={async () => { if (link && !link.link) { const r = await api.resetLink(link.user.id); setLink({ ...link, link: r.link }); return false; } }}>
        {link?.link ? <><p className="small">It works once, for 7 days. Send it only to the account's owner, through a channel you trust.</p><CopyField value={link.link} /></>
          : <p className="small">Whoever opens the link can set a new password for this account. Two-factor sign-in stays on if it was on.</p>}
      </Dialog>
      <Dialog open={!!suspending} title={`Suspend ${suspending?.email}?`} submit="Suspend" danger onClose={() => setSuspending(undefined)}
        onSubmit={async () => { if (suspending) { await api.updateUser(suspending.id, { status: "suspended" }); reload(); } }}>
        <p className="small">They are signed out of the website and their PCs stop getting licences, in every org. Nothing is deleted; you can reinstate them.</p>
      </Dialog>
    </div>
  );
}
