import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// In development the server runs on 8090 (uvicorn ntests_server.main:app --port 8090) and this proxies to it, so the
// session cookie stays same-origin exactly as in production, where the server serves the built site itself.
export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: [
      { find: "@ntests/contracts", replacement: fileURLToPath(new URL("../../packages/contracts/api.ts", import.meta.url)) },
      { find: "@ntests/ui/theme.css", replacement: fileURLToPath(new URL("../../packages/ui/src/theme.css", import.meta.url)) },
      { find: "@ntests/ui", replacement: fileURLToPath(new URL("../../packages/ui/src/index.ts", import.meta.url)) },
    ],
    dedupe: ["react", "react-dom"],
  },
  server: { port: 5174, proxy: { "/api": "http://localhost:8090", "/v1": "http://localhost:8090" } },
  build: { outDir: "dist", sourcemap: false },
});
