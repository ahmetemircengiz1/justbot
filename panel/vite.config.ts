import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The panel is served by the backend at /admin from its committed build (backend/app/static/panel),
// rebuilt and compared in CI, as the hosted chat page is. The page's CSP allows scripts and styles
// from its own origin only, so nothing may be inlined into index.html.
export default defineConfig({
  base: "/admin/",
  plugins: [react()],
  build: {
    outDir: "../backend/app/static/panel",
    emptyOutDir: true,
    target: "es2022",
    sourcemap: false,
    assetsInlineLimit: 0,
    modulePreload: { polyfill: false },
    chunkSizeWarningLimit: 600,
  },
});
