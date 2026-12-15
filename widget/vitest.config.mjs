import { defineConfig } from "vitest/config";

export default defineConfig({
  // loader.test.ts reads the committed widget.js, which lives in backend/app/static (outside widget/).
  server: { fs: { allow: [".."] } },
  test: {
    environment: "jsdom",
    include: ["test/**/*.test.ts"],
  },
});
