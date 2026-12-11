import { useNavigate } from "react-router";
import { api } from "../api";
import { Mascot } from "../components/Mascot";
import { useSession } from "../session";

export function NotAdmin() {
  const { me, setMe } = useSession();
  const navigate = useNavigate();
  return (
    <div className="solo"><div className="card">
      <div className="card-brand"><Mascot size={36} title="ntests" />No admin access</div>
      <p>{me?.email} is not an admin of any org. To sign in the desktop app, open the link it shows.</p>
      <button className="btn" onClick={async () => { await api.signOut().catch(() => {}); setMe(null); navigate("/sign-in"); }}>Sign out</button>
    </div></div>
  );
}
