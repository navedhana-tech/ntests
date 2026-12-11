import { Link } from "react-router";
import { api, type DeviceOut } from "../api";
import { Ago, Empty, ErrorBanner, Stat, useLoad } from "../components/ui";

/** Compares versions like 1.0.0-rc.1 and 0.9.4: numbers part by part, and a pre-release before its release. */
export function newer(a: string, b: string): number {
  const [ma, pa = ""] = a.split("-", 2);
  const [mb, pb = ""] = b.split("-", 2);
  const na = ma.split(".").map(Number), nb = mb.split(".").map(Number);
  for (let i = 0; i < Math.max(na.length, nb.length); i++) if ((na[i] ?? 0) !== (nb[i] ?? 0)) return (na[i] ?? 0) - (nb[i] ?? 0);
  if (pa === pb) return 0;
  return pa === "" ? 1 : pb === "" ? -1 : pa.localeCompare(pb, undefined, { numeric: true });
}

/** PCs someone should look at, worst first: model down, then out of date, then quiet for over a day. */
function attention(devices: DeviceOut[]): { d: DeviceOut; why: string }[] {
  const live = devices.filter((d) => !d.revoked_at);
  const latest = live.map((d) => d.app_version).filter((v): v is string => !!v).sort(newer).at(-1);
  const out: { d: DeviceOut; why: string; rank: number }[] = [];
  for (const d of live) {
    const quiet = !d.last_seen_at || Date.now() - new Date(d.last_seen_at).getTime() > 86400000;
    if (d.online && d.model_up === false) out.push({ d, why: "Local model not answering", rank: 0 });
    else if (latest && d.app_version && newer(d.app_version, latest) < 0) out.push({ d, why: `On ${d.app_version}; newest in use is ${latest}`, rank: 1 });
    else if (quiet) out.push({ d, why: "Not seen for over a day", rank: 2 });
  }
  return out.sort((a, b) => a.rank - b.rank);
}

export function OverviewPage() {
  const { data: o, error } = useLoad(api.overview, []);
  const devices = useLoad(() => api.devices(), []);
  const most = Math.max(1, ...(o?.app_versions.map((v) => v.count) ?? []));
  const todo = devices.data ? attention(devices.data) : [];
  return (
    <div className="page">
      <div className="page-head"><h1>Overview</h1></div>
      <ErrorBanner text={error ?? devices.error} />
      {o && <>
        <div className="stats">
          <Stat label="Orgs" value={o.orgs} />
          <Stat label="Users" value={o.users} />
          <Stat label="Devices online" value={o.devices_online} note={`of ${o.devices} signed in, ${o.devices_seen_24h} seen today`} />
          <Stat label="Runs, 24 h" value={o.runs_24h} note={o.runs_24h ? `${o.failed_runs_24h} failed (${Math.round((100 * o.failed_runs_24h) / o.runs_24h)}%)` : "None reported"} />
          <Stat label="Model down" value={o.model_down} note="Online PCs whose local model is not answering" />
          <Stat label="Licences ending" value={<Link to="/licences?state=ending">{o.licences_ending_14d}</Link>} note="In the next 14 days" />
        </div>
        <div className="grid-2">
          <section>
            <h2>Needs attention</h2>
            {todo.length === 0 ? <Empty>Every PC is up to date and answering.</Empty> : (
              <table className="table">
                <thead><tr><th>PC</th><th>Org</th><th>Why</th><th>Last seen</th></tr></thead>
                <tbody>{todo.map(({ d, why }) => (
                  <tr key={d.id}><td><Link to={`/devices/${d.id}`}>{d.name}</Link></td><td className="muted">{d.org_name}</td><td>{why}</td><td><Ago at={d.last_seen_at} /></td></tr>
                ))}</tbody>
              </table>
            )}
          </section>
          <section>
            <h2>App versions in use</h2>
            {o.app_versions.length === 0 ? <Empty>No PC has reported in yet.</Empty> : (
              <div className="bars">
                {o.app_versions.map((v) => (
                  <Link key={v.label} to={`/devices?version=${encodeURIComponent(v.label)}`} className="bar-row" style={{ color: "inherit" }}>
                    <span className="mono">{v.label}</span>
                    <span className="bar-track"><span className="bar-fill" style={{ display: "block", width: `${(100 * v.count) / most}%` }} /></span>
                    <span className="num muted">{v.count}</span>
                  </Link>
                ))}
              </div>
            )}
          </section>
        </div>
      </>}
    </div>
  );
}
