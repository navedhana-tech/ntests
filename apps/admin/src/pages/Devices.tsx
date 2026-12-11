import { useState } from "react";
import { Link, useParams, useSearchParams } from "react-router";
import { api, type DeviceOut } from "../api";
import { Ago, Badge, Dialog, Empty, ErrorBanner, dateTime, errorText, useLoad } from "../components/ui";

function Health({ d }: { d: DeviceOut }) {
  if (d.revoked_at) return <Badge tone="fail" dot>Signed out</Badge>;
  if (!d.online) return <Badge dot>Offline</Badge>;
  if (d.model_up === false) return <Badge tone="warn" dot>Model down</Badge>;
  return <Badge tone="pass" dot>Online</Badge>;
}

export function Devices() {
  const [params, setParams] = useSearchParams();
  const filters = { org_id: params.get("org_id") ?? undefined, version: params.get("version") ?? undefined, state: params.get("state") ?? "all" };
  const { data, error } = useLoad(() => api.devices(filters), [filters.org_id, filters.version, filters.state]);
  const set = (k: string, v: string) => { const p = new URLSearchParams(params); if (v) p.set(k, v); else p.delete(k); setParams(p); };
  return (
    <div className="page">
      <div className="page-head"><h1>Devices</h1></div>
      <div className="filters">
        <select aria-label="State" value={filters.state} onChange={(e) => set("state", e.target.value === "all" ? "" : e.target.value)}>
          <option value="all">All</option><option value="online">Online</option><option value="offline">Offline</option><option value="revoked">Signed out</option>
        </select>
        {filters.version && <button className="btn btn-small" onClick={() => set("version", "")}>Version {filters.version} ✕</button>}
        {filters.org_id && <button className="btn btn-small" onClick={() => set("org_id", "")}>One org ✕</button>}
      </div>
      <ErrorBanner text={error} />
      {data && (data.length === 0 ? <Empty>No PCs here. A PC appears once someone signs in the desktop app.</Empty> : (
        <table className="table">
          <thead><tr><th>PC</th><th>Org</th><th>Person</th><th>Health</th><th>App</th><th>Channel</th><th className="num">Runs 24 h</th><th className="num">Disk free</th><th>Last seen</th></tr></thead>
          <tbody>{data.map((d) => (
            <tr key={d.id}>
              <td><Link to={`/devices/${d.id}`}>{d.name}</Link><div className="small muted">{d.os}</div></td>
              <td><Link to={`/orgs/${d.org_id}`}>{d.org_name}</Link></td>
              <td className="muted">{d.user_email}</td>
              <td><Health d={d} /></td>
              <td className="mono">{d.app_version ?? <span className="muted">?</span>}</td>
              <td>{d.update_channel}</td>
              <td className="num">{d.runs_24h ?? ""}{d.failed_runs_24h ? <span className="muted"> ({d.failed_runs_24h} failed)</span> : null}</td>
              <td className="num">{d.disk_free_gb != null ? `${Math.round(d.disk_free_gb)} GB` : ""}</td>
              <td><Ago at={d.last_seen_at} /></td>
            </tr>
          ))}</tbody>
        </table>
      ))}
    </div>
  );
}

export function DeviceDetailPage() {
  const { id = "" } = useParams();
  const { data, error, reload } = useLoad(() => api.device(id), [id]);
  const [revoking, setRevoking] = useState(false);
  const [actionError, setActionError] = useState<string>();
  if (!data) return <div className="page"><ErrorBanner text={error} /></div>;
  const d = data.device;
  return (
    <div className="page">
      <div className="crumb"><Link to="/devices">Devices</Link></div>
      <div className="page-head"><h1>{d.name}</h1><Health d={d} /><span className="grow" />
        {!d.revoked_at && <button className="btn btn-danger" onClick={() => setRevoking(true)}>Sign out this PC</button>}
      </div>
      <ErrorBanner text={actionError} />
      <div className="grid-2">
        <dl className="kv">
          <dt>Org</dt><dd><Link to={`/orgs/${d.org_id}`}>{d.org_name}</Link></dd>
          <dt>Person</dt><dd>{d.user_email}</dd>
          <dt>System</dt><dd>{d.os}</dd>
          <dt>Signed in</dt><dd>{dateTime(d.registered_at)}</dd>
          <dt>Last seen</dt><dd><Ago at={d.last_seen_at} /></dd>
          {d.revoked_at && <><dt>Signed out</dt><dd>{dateTime(d.revoked_at)}</dd></>}
        </dl>
        <dl className="kv">
          <dt>App</dt><dd className="mono">{d.app_version ?? "?"}</dd>
          <dt>Engine</dt><dd className="mono">{d.engine_version ?? "?"}</dd>
          <dt>Agents</dt><dd className="mono">{d.agents_version ?? "?"}</dd>
          <dt>Local model</dt><dd>{d.model_up == null ? "?" : d.model_up ? "Answering" : "Not answering"}</dd>
          <dt>Disk free</dt><dd>{d.disk_free_gb != null ? `${d.disk_free_gb.toFixed(1)} GB` : "?"}</dd>
          <dt>Update channel</dt>
          <dd><select aria-label="Update channel" value={d.update_channel} disabled={!!d.revoked_at}
            onChange={async (e) => { setActionError(undefined); try { await api.setChannel(d.id, e.target.value as "stable" | "beta"); reload(); } catch (err) { setActionError(errorText(err)); } }}>
            <option value="stable">Stable</option><option value="beta">Beta</option></select></dd>
        </dl>
      </div>
      <section className="section">
        <h2>Recent heartbeats</h2>
        <p className="small muted">Exactly what the PC sent, every 15 minutes while the app is open. It carries no web addresses, page text, test data or file paths.</p>
        {data.heartbeats.length === 0 ? <Empty>No heartbeat yet.</Empty> : (
          <table className="table">
            <thead><tr><th>When</th><th>App</th><th>Model</th><th className="num">Runs 24 h</th><th className="num">Failed</th><th className="num">Projects</th><th className="num">Disk free</th></tr></thead>
            <tbody>{data.heartbeats.map((h) => {
              const p = h.payload as Record<string, string | number | boolean>;
              return <tr key={h.at}><td>{dateTime(h.at)}</td><td className="mono">{String(p.app_version)}</td><td>{p.model_up ? "Up" : "Down"}</td>
                <td className="num">{String(p.runs_24h)}</td><td className="num">{String(p.failed_runs_24h)}</td><td className="num">{String(p.projects)}</td><td className="num">{Math.round(Number(p.disk_free_gb))} GB</td></tr>;
            })}</tbody>
          </table>
        )}
      </section>
      <Dialog open={revoking} title={`Sign out ${d.name}?`} submit="Sign out" danger onClose={() => setRevoking(false)}
        onSubmit={async () => { await api.revokeDevice(d.id); reload(); }}>
        <p className="small">Its access stops at once. The app keeps all its local projects and results, and the person can sign in again.</p>
      </Dialog>
    </div>
  );
}
