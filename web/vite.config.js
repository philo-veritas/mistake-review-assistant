import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, "..", "");
  const target =
    process.env.VITE_API_TARGET ||
    env.VITE_API_TARGET ||
    `http://127.0.0.1:${process.env.DEPLOY_RUN_PORT || env.DEPLOY_RUN_PORT || 5000}`;
  return {
    plugins: [react()],
    server: {
      port: 5173,
      proxy: {
        "/api": target,
        "/healthz": target,
      },
    },
    build: {
      outDir: "dist",
      emptyOutDir: true,
    },
  };
});
