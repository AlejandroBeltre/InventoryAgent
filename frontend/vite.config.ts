import react from "@vitejs/plugin-react";
import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";

// Dev: the browser talks to this server only; /api is proxied to the Django API so the refresh
// cookie (HttpOnly, SameSite=Strict, path /api/auth/token/) is same-origin. Production serves the
// SPA and the API under one registrable domain (S2-01 review). Names only in .env.example.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "");
  const apiTarget = env["VITE_DEV_API_PROXY_TARGET"] ?? "http://localhost:8000";
  const port = Number(process.env.PORT) || 5173;
  return {
    plugins: [react()],
    server: {
      host: "0.0.0.0",
      port,
      allowedHosts: ["inventory-agent.up.railway.app"],
      proxy: { "/api": { target: apiTarget, changeOrigin: false } },
    },
    test: {
      environment: "jsdom",
      include: ["src/**/*.test.{ts,tsx}"],
      setupFiles: ["src/test/setup.ts"],
      css: false,
    },
  };
});
