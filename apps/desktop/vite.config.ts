import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const ui = (path: string) => fileURLToPath(new URL(`../../packages/ui/src/${path}`, import.meta.url));

// The desktop app (python -m ntests.desktop --dev) shows this address; a fixed port so it can find it.
// packages/ui is compiled from source; dedupe makes its React the app's own.
export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  resolve: {
    alias: [
      { find: "@ntests/ui/theme.css", replacement: ui("theme.css") },
      { find: "@ntests/ui", replacement: ui("index.ts") },
    ],
    dedupe: ["react", "react-dom"],
  },
  server: { port: 1420, strictPort: true, fs: { allow: ["../.."] } },
});
