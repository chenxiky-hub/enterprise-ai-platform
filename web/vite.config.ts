import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 开发期同源代理：前端打 /v1/*，Vite 转发到平台网关，避免 CORS 与跨域 cookie 问题
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/v1": { target: "http://127.0.0.1:9000", changeOrigin: false },
    },
  },
});
