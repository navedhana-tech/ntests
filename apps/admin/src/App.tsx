import type { ReactNode } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router";
import { Shell } from "./components/Shell";
import { Audit } from "./pages/Audit";
import { DeviceApprove } from "./pages/DeviceApprove";
import { DeviceDetailPage, Devices } from "./pages/Devices";
import { Licences } from "./pages/Licences";
import { NotAdmin } from "./pages/NotAdmin";
import { OrgDetailPage } from "./pages/OrgDetail";
import { Orgs } from "./pages/Orgs";
import { OverviewPage } from "./pages/Overview";
import { SetPassword } from "./pages/SetPassword";
import { SetupTwoFactor } from "./pages/SetupTwoFactor";
import { SignIn } from "./pages/SignIn";
import { UsersPage } from "./pages/Users";
import { adminAccess, SessionProvider, useSession } from "./session";

function SignedIn({ children }: { children: ReactNode }) {
  const { me } = useSession();
  const where = useLocation();
  if (me === undefined) return null;
  if (me === null) return <Navigate to={`/sign-in?next=${encodeURIComponent(where.pathname + where.search)}`} replace />;
  return children;
}

function AdminOnly({ children }: { children: ReactNode }) {
  const { me } = useSession();
  if (!me) return null;
  const access = adminAccess(me);
  if (access.needsTotp) return <Navigate to="/two-factor" replace />;
  if (!access.allowed) return <NotAdmin />;
  return children;
}

export function App() {
  return (
    <SessionProvider>
      <BrowserRouter>
        <Routes>
          <Route path="/sign-in" element={<SignIn />} />
          <Route path="/set-password" element={<SetPassword />} />
          <Route path="/device" element={<SignedIn><DeviceApprove /></SignedIn>} />
          <Route path="/two-factor" element={<SignedIn><SetupTwoFactor /></SignedIn>} />
          <Route element={<SignedIn><AdminOnly><Shell /></AdminOnly></SignedIn>}>
            <Route index element={<OverviewPage />} />
            <Route path="orgs" element={<Orgs />} />
            <Route path="orgs/:id" element={<OrgDetailPage />} />
            <Route path="users" element={<UsersPage />} />
            <Route path="devices" element={<Devices />} />
            <Route path="devices/:id" element={<DeviceDetailPage />} />
            <Route path="licences" element={<Licences />} />
            <Route path="audit" element={<Audit />} />
          </Route>
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </BrowserRouter>
    </SessionProvider>
  );
}
