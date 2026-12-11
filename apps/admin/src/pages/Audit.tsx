import { useEffect, useState } from "react";
import { api, type AuditOut } from "../api";
import { Empty, ErrorBanner, dateTime, errorText } from "../components/ui";

export function Audit() {
  const [action, setAction] = useState("");
  const [actor, setActor] = useState("");
  const [rows, setRows] = useState<AuditOut[]>([]);
  const [more, setMore] = useState(false);
  const [error, setError] = useState<string>();
  const load = async (before?: number) => {
    try {
      const page = await api.audit({ action, actor, before });
      setRows((r) => (before ? [...r, ...page] : page));
      setMore(page.length === 100);
      setError(undefined);
    } catch (e) { setError(errorText(e)); }
  };
  useEffect(() => { const t = setTimeout(() => load(), 250); return () => clearTimeout(t); }, [action, actor]);
  return (
    <div className="page">
      <div className="page-head"><h1>Audit log</h1><span className="small muted">Every admin action and sign-in, kept a year. Nobody can edit it.</span></div>
      <div className="filters">
        <input type="search" placeholder="Action, e.g. device. or licence.revoked" value={action} onChange={(e) => setAction(e.target.value)} aria-label="Action" />
        <input type="search" placeholder="Who" value={actor} onChange={(e) => setActor(e.target.value)} aria-label="Who" />
      </div>
      <ErrorBanner text={error} />
      {rows.length === 0 ? <Empty>Nothing logged{action || actor ? " that matches" : " yet"}.</Empty> : <>
        <table className="table">
          <thead><tr><th>When</th><th>Who</th><th>Action</th><th>Target</th><th>Org</th><th>Details</th><th>IP</th></tr></thead>
          <tbody>{rows.map((e) => (
            <tr key={e.id}>
              <td className="small" style={{ whiteSpace: "nowrap" }}>{dateTime(e.at)}</td>
              <td>{e.actor ?? <span className="muted">System</span>}</td>
              <td className="mono">{e.action}</td>
              <td>{e.target}</td>
              <td className="muted">{e.org_name}</td>
              <td className="small muted mono">{Object.entries(e.details).map(([k, v]) => `${k}: ${String(v)}`).join(", ")}</td>
              <td className="small muted mono">{e.ip}</td>
            </tr>
          ))}</tbody>
        </table>
        {more && <div style={{ marginTop: 12 }}><button className="btn" onClick={() => load(rows[rows.length - 1]?.id)}>Older</button></div>}
      </>}
    </div>
  );
}
