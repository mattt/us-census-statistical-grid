import { cloudflareTest } from "@cloudflare/vitest-plugin";
import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    projects: [
      // The page's modules, in Node.js.
      { test: { name: "site", include: ["src/**/*.test.ts", "scripts/**/*.test.ts"] } },
      // The Worker, in the Workers runtime, with a local R2 bucket for GRID.
      {
        plugins: [cloudflareTest({ wrangler: { configPath: "./wrangler.jsonc" } })],
        test: { name: "worker", include: ["worker/**/*.test.ts"] },
      },
    ],
  },
});
