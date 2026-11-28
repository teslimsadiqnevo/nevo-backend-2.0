/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Live mode talks to the backend through this proxy, so the browser never
// needs a CORS rule for localhost. NEVO_API picks which backend: a local
// uvicorn by default. Pointing it at production (api.nevolearning.com) means
// a real account and, on the tiers screen, real money: Paystack is live there.
const target = process.env.NEVO_API ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": { target, changeOrigin: true, secure: true },
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
