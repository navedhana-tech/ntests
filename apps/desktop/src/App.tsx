import { HashRouter, Navigate, Route, Routes } from "react-router";
import { Shell } from "./components/Shell";
import { Home } from "./screens/Home";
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
          <Route index element={<Home />} />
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
