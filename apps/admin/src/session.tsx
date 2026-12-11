import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api, type Me } from "./api";

interface Session { me: Me | null | undefined; setMe: (m: Me | null) => void; refresh: () => Promise<void> }

const Ctx = createContext<Session>({ me: undefined, setMe: () => {}, refresh: async () => {} });

/** Who is signed in: undefined while checking, null when nobody is. */
export function SessionProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>();
  const refresh = useCallback(() => api.me().then(setMe, () => setMe(null)), []);
  useEffect(() => {
    refresh();
    const out = () => setMe(null);
    window.addEventListener("ntests:signed-out", out);
    return () => window.removeEventListener("ntests:signed-out", out);
  }, [refresh]);
  return <Ctx.Provider value={{ me, setMe, refresh }}>{children}</Ctx.Provider>;
}

export const useSession = () => useContext(Ctx);

/** Can this person use the admin pages, and are they staff? Mirrors the server's own check (deps.admin). */
export function adminAccess(me: Me): { allowed: boolean; platform: boolean; needsTotp: boolean } {
  if (me.platform_admin) return { allowed: me.totp_on, platform: true, needsTotp: !me.totp_on };
  return { allowed: me.orgs.some((o) => o.role === "admin"), platform: false, needsTotp: false };
}

export function useTheme(): [string, () => void] {
  const [theme, setTheme] = useState(() => localStorage.getItem("ntests-admin-theme") ?? (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark"));
  useEffect(() => { document.documentElement.dataset.theme = theme; localStorage.setItem("ntests-admin-theme", theme); }, [theme]);
  return [theme, () => setTheme((t) => (t === "dark" ? "light" : "dark"))];
}
