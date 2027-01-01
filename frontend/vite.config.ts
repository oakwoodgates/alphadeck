/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// Dev: proxy API calls to the FastAPI backend so the SPA can use same-origin relative URLs (no CORS).
export default defineConfig({
  plugins: [react()],
  build: {
    // A dashboard's thumbnail.svg (docs/DASHBOARDS.md, "Thumbnails") stays its own small file. Under 4 KB Vite
    // would inline each drawing into the main chunk as a data URL (about 73 KB raw for 27 of them, measured),
    // and every page loads that chunk. Every other asset keeps Vite's default (undefined = inline under 4 KB).
    assetsInlineLimit: (file) => (/[\\/]thumbnail\.svg$/.test(file) ? false : undefined),
  },
  server: {
    proxy: {
      // The whole API rides /api (see src/api/client.ts) so the SPA owns every other path for its
      // client-side routes. Strip the prefix — the backend never sees /api. Keep in sync with nginx.conf.
      // The long timeout (ms) covers the synchronous research calls (Build Studio's blueprint draft with
      // web search, minutes), in concert with nginx + llm_research_timeout_s (300s).
      "/api": {
        target: "http://127.0.0.1:8000",
        rewrite: (p) => p.replace(/^\/api/, ""),
        proxyTimeout: 300_000,
        timeout: 300_000,
      },
    },
  },
  // Two kinds of test, told apart by the file name. `*.test.ts` is plain logic and runs in Node with no DOM: starting
  // jsdom costs most files more than their tests do. `*.test.tsx` renders and runs in jsdom with React Testing
  // Library. A `.test.ts` file that touches the DOM fails (src/test/setup.node.ts): name it `.test.tsx`. Tests sit
  // next to the code and stay out of `tsc -b` (tsconfig.app.json); `npm run typecheck:tests` checks them
  // (tsconfig.test.json).
  test: {
    globals: true,
    // A guard that reads every source file, or a page test on a busy machine, can pass 5 s (the default) with nothing
    // wrong. A real hang still fails.
    testTimeout: 15_000,
    projects: [
      {
        extends: true,
        test: {
          name: "logic",
          environment: "node",
          setupFiles: ["./src/test/setup.node.ts"],
          include: ["src/**/*.test.ts"],
        },
      },
      {
        extends: true,
        test: {
          name: "dom",
          environment: "jsdom",
          setupFiles: ["./src/test/setup.ts"],
          include: ["src/**/*.test.tsx"],
        },
      },
    ],
  },
});
