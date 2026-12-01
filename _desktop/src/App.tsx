import { HashRouter, Navigate, Route, Routes } from "react-router";
import { Shell } from "./components/Shell";
import { Agents } from "./screens/Agents";
import { Home } from "./screens/Home";
import { Project } from "./screens/Project";
import { RunView } from "./screens/RunView";
import { Runs } from "./screens/Runs";
import { Settings } from "./screens/Settings";

export default function App() {
  return (
    <HashRouter>
      <Routes>
        <Route element={<Shell />}>
          <Route index element={<Home />} />
          <Route path="runs" element={<Runs />} />
          <Route path="runs/:runId" element={<RunView />} />
          <Route path="agents" element={<Agents />} />
          <Route path="settings" element={<Settings />} />
          <Route path="p/:projectId" element={<Project />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </HashRouter>
  );
}
