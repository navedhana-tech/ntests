// Not part of the app: draws the mascots for checking and for making the icon files (see docs/desktop/PLAN.md).
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import "@fontsource-variable/sora";
import { Mascot, MASCOT_TITLES } from "./components/Mascot";
const q = new URLSearchParams(location.search);
const cap = (t: string) => t === "ntests" ? "ntests" : t.replace(/\b\w/g, (c) => c.toUpperCase()).replace("Api", "API");
const light = q.get("t") === "light";
const icon = Number(q.get("icon"));
(window as unknown as { svg: (face: boolean) => string }).svg = (face) => renderToStaticMarkup(<Mascot size={64} face={face} />);
createRoot(document.getElementById("g")!).render(icon
  ? <div id="icon" style={{ width: icon, height: icon }}><Mascot size={icon} face={icon <= 48} /></div>
  : <div style={{ fontFamily: "Sora Variable", background: light ? "#fff" : "#1f1f1f", color: light ? "#222" : "#ddd", padding: 24, display: "grid", gridTemplateColumns: "repeat(7, 150px)", gap: 18 }}>
    {[...MASCOT_TITLES, "Contractor"].map((t) => (
      <div key={t} style={{ textAlign: "center", fontSize: 12 }}>
        <Mascot who={t} size={120} /><div style={{ display: "flex", gap: 8, justifyContent: "center", alignItems: "center" }}><Mascot who={t} size={32} /><Mascot who={t} size={20} /></div><div>{cap(t)}</div>
      </div>))}
  </div>);
