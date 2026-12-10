import type { Finding, Understanding } from "../../api/types";
import { Badge } from "../../components/ui";

type State = "bugs" | "fine" | "untested";
const STATE: Record<State, [string, string]> = { bugs: ["Has bugs", "fail"], fine: ["Tested, fine", "pass"], untested: ["Not tested yet", "muted"] };

/**
 * Every page the team knows, as a tile coloured by what testing says: open bugs or a flow that did not work, tested and
 * fine, or not tested yet. Look changes and accessibility or speed problems from the Site analyst's last check show too.
 */
export function SiteMapGrid({ u, tickets, onOpenPage }: { u: Understanding; tickets: Finding[]; onOpenPage: (page: string) => void }) {
  const open = tickets.filter((t) => t.status === "open");
  const pages = u.pages.map((p) => {
    const flows = u.flows.filter((f) => f.page === p.page);
    const bugs = open.filter((t) => t.page === p.page).length;
    const failed = flows.filter((f) => f.verdict === "did_not_work").length;
    const tried = flows.filter((f) => f.history.length > 0).length;
    const q = u.quality.find((x) => x.page === p.page);
    const state: State = bugs || failed ? "bugs" : tried ? "fine" : "untested";
    return { p, flows, bugs, failed, tried, q, state };
  });
  const count = (s: State) => pages.filter((x) => x.state === s).length;
  const order: State[] = ["bugs", "untested", "fine"];
  pages.sort((a, b) => order.indexOf(a.state) - order.indexOf(b.state) || a.p.page.localeCompare(b.p.page));
  if (!pages.length) return <p className="muted">No page learned yet.</p>;
  return (
    <div className="stack">
      <div className="glance">
        {order.map((s) => <span key={s} className={`tone-${STATE[s][1]}`}><strong>{count(s)}</strong> {STATE[s][0].toLowerCase()}</span>)}
        <span><strong>{pages.length}</strong> pages in all</span>
      </div>
      <div className="map-grid">
        {pages.map(({ p, flows, bugs, failed, tried, q, state }) => (
          <button key={p.page} className={`map-tile map-${state}`} onClick={() => onOpenPage(p.page)} title={p.purpose}>
            <span className="map-head"><span className="mono truncate">{p.page}</span><Badge tone={STATE[state][1]}>{STATE[state][0]}</Badge></span>
            <span className="small muted map-purpose">{p.purpose || "Purpose not worked out yet"}</span>
            <span className="small map-facts">
              <span>{flows.length ? `${tried} of ${flows.length} flows tried` : "No flows found here yet"}</span>
              {failed > 0 && <span className="tone-fail">{failed} did not work</span>}
              {bugs > 0 && <span className="tone-fail">{bugs} open {bugs === 1 ? "bug" : "bugs"}</span>}
              {q && q.issues.length > 0 && <span className="tone-warn">{q.issues.length} accessibility</span>}
              {q && q.slow.length > 0 && <span className="tone-warn">slow: {q.slow.join(", ")}</span>}
              {q && q.looksChanged !== null && q.looksChanged > 0.02 && <span className="tone-info">look changed {Math.round(q.looksChanged * 100)}%</span>}
            </span>
          </button>
        ))}
      </div>
    </div>
  );
}
