import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The desktop app (python -m ntests.desktop --dev) shows this address; a fixed port so it can find it.
export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  server: { port: 1420, strictPort: true },
});
