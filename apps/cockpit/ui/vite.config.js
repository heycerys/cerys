import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import { svelte } from "@sveltejs/vite-plugin-svelte";

const gateway = process.env.CERYS_APP_GATEWAY_URL || "http://127.0.0.1:8765";
const here = (path) => fileURLToPath(new URL(path, import.meta.url));

export default defineConfig({
  plugins: [svelte()],
  base: "./",
  resolve: {
    alias: { "@cockpit": here("./src") },
    dedupe: ["svelte"],                    // an add-on's components live outside this folder (src/lib/addons.js)
  },
  server: {
    host: "127.0.0.1",
    port: 1420,
    strictPort: true,
    fs: { allow: [here("."), here("../../../addons")] },
    proxy: {
      "/api": {
        target: gateway,
        changeOrigin: false,
      },
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    sourcemap: false,
  },
});
