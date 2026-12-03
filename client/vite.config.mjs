import { defineConfig } from 'vite';

export default defineConfig({
  envPrefix: 'REACT_APP_',
  build: { outDir: process.env.BUILD_PATH || 'build' },
});
