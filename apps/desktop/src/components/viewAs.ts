/**
 * Who is looking: a client who wants to know if the site can ship, a project manager who plans and follows the work, or a
 * developer who fixes what broke. It changes what the app leads with, not what anyone may do: every screen stays reachable.
 */
import { useCallback, useState } from "react";
import { Briefcase, Code2, Store, type LucideIcon } from "lucide-react";

export type ViewAs = "client" | "manager" | "developer";

export const VIEWS: Record<ViewAs, { label: string; icon: LucideIcon; wants: string }> = {
  client: { label: "Client", icon: Store, wants: "Can we release, and what is wrong?" },
  manager: { label: "Project manager", icon: Briefcase, wants: "What is planned, who is on it, what waits on me?" },
  developer: { label: "Developer", icon: Code2, wants: "What broke, how do I see it, how do I run it again?" },
};

const KEY = "ntests.viewAs";

function saved(): ViewAs {
  try {
    const v = localStorage.getItem(KEY);
    if (v === "client" || v === "manager" || v === "developer") return v;
  } catch { /* no storage: the default */ }
  return "manager";
}

export function useViewAsState(): [ViewAs, (v: ViewAs) => void] {
  const [view, setView] = useState<ViewAs>(saved);
  const set = useCallback((v: ViewAs) => {
    setView(v);
    try {
      localStorage.setItem(KEY, v);
    } catch { /* kept for this session only */ }
  }, []);
  return [view, set];
}
