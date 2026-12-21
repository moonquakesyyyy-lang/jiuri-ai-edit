import { fileURLToPath, URL } from 'node:url';
import vue from '@vitejs/plugin-vue';
import { defineConfig, type Plugin } from 'vite';
import { apiVersion, appVersion, versionDefines } from './build-version';

function buildInfoManifest(): Plugin {
  return {
    name: 'build-info-manifest',
    generateBundle() {
      this.emitFile({
        type: 'asset',
        fileName: 'build-info.json',
        source: JSON.stringify({
          app_version: appVersion,
          api_version: apiVersion,
          built_at: new Date().toISOString(),
        }, null, 2) + '\n',
      });
    },
  };
}

export default defineConfig({
  base: './',
  plugins: [vue(), buildInfoManifest()],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  define: versionDefines,
  server: {
    proxy: { '/api/v1': 'http://127.0.0.1:8000' },
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.replaceAll('\\', '/').includes('/@vue-flow/core/')) {
            return 'vue-flow';
          }
        },
      },
    },
  },
});
