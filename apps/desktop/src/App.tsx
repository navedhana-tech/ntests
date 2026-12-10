import { HashRouter, Navigate, Route, Routes } from "react-router";
import { Shell } from "./components/Shell";
import { Floor } from "./screens/floor/Floor";
import { Dashboard } from "./screens/home/Dashboard";
import { Home } from "./screens/Home";
import { Inbox } from "./screens/inbox/Inbox";
import { Lines } from "./screens/lines/Lines";
import { Tickets } from "./screens/tickets/Tickets";
import { Project } from "./screens/Project";
import { WorkOrder } from "./screens/workorder/WorkOrder";
import { Runs } from "./screens/Runs";
import { Settings } from "./screens/Settings";
import { Team } from "./screens/Team";

export default function App() {
  return (
    <HashRouter>
      <Routes>
        <Route element={<Shell />}>
          <Route index element={<Dashboard />} />
          <Route path="floor" element={<Floor />} />
          <Route path="clients" element={<Home />} />
          <Route path="inbox" element={<Inbox />} />
          <Route path="tickets" element={<Tickets />} />
          <Route path="lines" element={<Lines />} />
          <Route path="runs" element={<Runs />} />
          <Route path="runs/:runId" element={<WorkOrder />} />
          <Route path="team" element={<Team />} />
          <Route path="agents" element={<Navigate to="/team" replace />} />
          <Route path="settings" element={<Settings />} />
          <Route path="p/:projectId" element={<Project />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </HashRouter>
  );
}
