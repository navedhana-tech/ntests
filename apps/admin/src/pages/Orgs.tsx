import { Plus } from "@phosphor-icons/react";
import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { api } from "../api";
import { Badge, Dialog, Empty, ErrorBanner, dateOnly, useLoad } from "../components/ui";
import { adminAccess, useSession } from "../session";

export function Orgs() {
  const { me } = useSession();
  const platform = me ? adminAccess(me).platform : false;
  const navigate = useNavigate();
  const [search, setSearch] = useState("");
  const { data, error } = useLoad(() => api.orgs(search), [search]);
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState("");
  return (
    <div className="page">
      <div className="page-head">
        <h1>Orgs</h1><span className="grow" />
        {platform && <button className="btn btn-primary" onClick={() => { setName(""); setAdding(true); }}><Plus size={14} weight="bold" />New org</button>}
      </div>
      <div className="filters"><input type="search" placeholder="Search by name" value={search} onChange={(e) => setSearch(e.target.value)} aria-label="Search orgs" /></div>
      <ErrorBanner text={error} />
      {data && (data.length === 0 ? <Empty>No orgs{search ? " match" : " yet"}.</Empty> : (
        <table className="table">
          <thead><tr><th>Name</th><th>Status</th><th>Plan</th><th className="num">Members</th><th className="num">Devices</th><th>Licence ends</th><th>Created</th></tr></thead>
          <tbody>
            {data.map((o) => (
              <tr key={o.id}>
                <td><Link to={`/orgs/${o.id}`}>{o.name}</Link></td>
                <td>{o.status === "active" ? <Badge tone="pass" dot>Active</Badge> : <Badge tone="fail" dot>Suspended</Badge>}</td>
                <td>{o.plan ?? <span className="muted">No licence</span>}</td>
                <td className="num">{o.members}{o.seats ? <span className="muted"> / {o.seats}</span> : null}</td>
                <td className="num">{o.devices}</td>
                <td>{dateOnly(o.licence_ends)}</td>
                <td className="muted">{dateOnly(o.created_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ))}
      <Dialog open={adding} title="New org" submit="Create" onClose={() => setAdding(false)} onSubmit={async () => { const o = await api.createOrg(name); navigate(`/orgs/${o.id}`); }}>
        <label className="field">Name<input required maxLength={200} value={name} onChange={(e) => setName(e.target.value)} autoFocus /></label>
        <p className="small muted">Next, issue it a licence and add its first org admin.</p>
      </Dialog>
    </div>
  );
}
