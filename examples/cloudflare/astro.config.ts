import { defineConfig, envField } from "astro/config";

// The archive that the map reads. By default, the Hugging Face dataset,
// which answers range requests with open CORS headers. A Cloudflare
// deployment sets PUBLIC_PMTILES_URL to a path on its own origin, such as
// /data/2026-11/grid_2026-11.pmtiles, which the Worker serves from R2.
const HUGGING_FACE_URL =
  "https://huggingface.co/datasets/mattt/us-census-statistical-grid/resolve/main/2026-11/grid_2026-11.pmtiles";

// One static page. The only page URL is "/", so the trailing-slash policy
// has nothing to redirect.
export default defineConfig({
  output: "static",
  trailingSlash: "always",
  build: { format: "directory" },
  server: { port: 4731 },
  devToolbar: { enabled: false },
  env: {
    schema: {
      PUBLIC_PMTILES_URL: envField.string({
        context: "client",
        access: "public",
        default: HUGGING_FACE_URL,
      }),
    },
  },
});
