import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 开发态把 /api 代理到 Django runserver（8214），与判分器同一后端。
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5214,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8214",
        changeOrigin: true,
      },
    },
  },
});