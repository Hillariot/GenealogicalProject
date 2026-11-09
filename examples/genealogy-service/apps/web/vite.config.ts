import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '');
  const target = env.WEB_API_PROXY_TARGET || 'http://127.0.0.1:8000';
  if (!/^https?:\/\//.test(target)) throw new Error('WEB_API_PROXY_TARGET must be HTTP(S)');
  return {
    plugins: [react()],
    optimizeDeps: { include: ['utif'] },
    server: { port: 3000, strictPort: true, proxy: { '/api': { target, changeOrigin: true } } },
    preview: { port: 3000, strictPort: true },
  };
});
