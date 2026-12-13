import { Buildings, Certificate, ClockCounterClockwise, Desktop, Gauge, Moon, SignOut, Sun, Users } from "@phosphor-icons/react";
import { NavLink, Outlet, useNavigate } from "react-router";
import { api } from "../api";
import { adminAccess, useSession, useTheme } from "../session";
import { Mascot } from "@ntests/ui";

const PAGES = [
  { to: "/", label: "Overview", icon: Gauge, end: true },
  { to: "/orgs", label: "Orgs", icon: Buildings },
  { to: "/users", label: "Users", icon: Users },
  { to: "/devices", label: "Devices", icon: Desktop },
  { to: "/licences", label: "Licences", icon: Certificate },
  { to: "/audit", label: "Audit log", icon: ClockCounterClockwise },
];

/** VS Code's frame: a title bar across the top and the 48 px activity bar, with the page filling the rest at full width. */
export function Shell() {
  const { me, setMe } = useSession();
  const [theme, toggleTheme] = useTheme();
  const navigate = useNavigate();
  if (!me) return null;
  const { platform } = adminAccess(me);
  const scope = platform ? "Platform admin, all orgs" : `Org admin: ${me.orgs.filter((o) => o.role === "admin").map((o) => o.name).join(", ")}`;
  return (
    <div className="frame">
      <header className="titlebar">
        <Mascot size={22} title="ntests" />
        <span className="titlebar-name">ntests admin</span>
        <span className="titlebar-scope">{scope}</span>
        <span className="titlebar-right">{me.email}</span>
      </header>
      <nav className="rail" aria-label="Pages">
        {PAGES.map(({ to, label, icon: Icon, end }) => (
          <NavLink key={to} to={to} end={end} className={({ isActive }) => `rail-item${isActive ? " active" : ""}`} aria-label={label}>
            <Icon size={24} /><span className="rail-tip">{label}</span>
          </NavLink>
        ))}
        <div className="rail-foot">
          <button className="rail-item" onClick={toggleTheme} aria-label={theme === "dark" ? "Light theme" : "Dark theme"}>
            {theme === "dark" ? <Sun size={24} /> : <Moon size={24} />}<span className="rail-tip">{theme === "dark" ? "Light theme" : "Dark theme"}</span>
          </button>
          <button className="rail-item" aria-label="Sign out" onClick={async () => { await api.signOut().catch(() => {}); setMe(null); navigate("/sign-in"); }}>
            <SignOut size={24} /><span className="rail-tip">Sign out</span>
          </button>
        </div>
      </nav>
      <main className="main"><Outlet /></main>
    </div>
  );
}
