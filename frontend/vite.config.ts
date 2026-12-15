import adapter from '@sveltejs/adapter-node';
import { sveltekit } from '@sveltejs/kit/vite';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';
import { defineConfig } from 'vite';

export default defineConfig({
  plugins: [
    sveltekit({
      preprocess: vitePreprocess(),
      adapter: adapter(),
      csrf: {
        // Self-hosted, single-origin app. Session auth uses a SameSite=Lax +
        // HttpOnly cookie, which already prevents cross-site POSTs from carrying
        // credentials. SvelteKit's Origin header check 403s legit multipart
        // uploads (OPML import) when the computed request origin differs from
        // the browser-visible one behind the adapter/proxy. Disable it.
        trustedOrigins: ['*']
      }
    })
  ],
  server: {
    proxy: {
      // Backend on :8000 during development
      '/api': { target: 'http://localhost:8000', changeOrigin: true }
    }
  }
});
