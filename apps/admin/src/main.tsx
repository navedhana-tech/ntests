import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./styles.css";

document.documentElement.dataset.theme = localStorage.getItem("ntests-admin-theme") ?? (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark");

createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
