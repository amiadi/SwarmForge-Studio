/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Served by the API at /app/ (app/api/routers/web.py). `npm run dev`
// proxies the API, so a dev server works against a running dev stack:
// SWARMFORGE_API=http://localhost:8000 npm run dev
const api = process.env.SWARMFORGE_API ?? "http://localhost:8000";

export default defineConfig({
  base: "/app/",
  plugins: [react()],
  build: {
    outDir: "dist",
    // No inline scripts or styles: the API's Content-Security-Policy
    // allows only files from the same origin.
    assetsInlineLimit: 0,
    sourcemap: false,
  },
  server: {
    proxy: {
      "/v1": { target: api, changeOrigin: true },
      "/app/config.json": { target: api, changeOrigin: true },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["src/test-setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
    // Above asyncUtilTimeout (src/test-setup.ts), so a slow wait fails with its own message.
    testTimeout: 15000,
  },
});
