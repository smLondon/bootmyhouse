import { defineConfig } from 'vite';
import { svelte } from '@sveltejs/vite-plugin-svelte';
import legacy from '@vitejs/plugin-legacy';

export default defineConfig({
  plugins: [
    svelte(),
    // Smart TV browsers lag years behind (LG webOS 5 = Chromium 68, webOS 6 =
    // Chromium 79). Browsers older than about 2022 get a second, compiled-down
    // and polyfilled copy of the app; current ones load the normal build.
    // ios >= 10: the kiosk iPad 4 stops at iOS 10.3 (Safari 10.1). Browserslist
    // counts iOS Safari separately from desktop Safari, so it needs naming.
    legacy({ targets: ['chrome >= 49', 'safari >= 10', 'ios >= 10', 'firefox >= 60'] }),
  ],
  build: { cssTarget: ['chrome64', 'safari10.1', 'ios10.3'] },
  server: {
    // In dev, the backend runs separately on :8000.
    // xfwd passes on the real client address, so /admin still asks for the
    // password when reached from another device through this dev server.
    proxy: {
      '/api': { target: 'http://localhost:8000', xfwd: true },
      '/photos': { target: 'http://localhost:8000', xfwd: true },
      '/admin': { target: 'http://localhost:8000', xfwd: true },
    },
  },
});
