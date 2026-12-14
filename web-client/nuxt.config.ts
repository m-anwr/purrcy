export default defineNuxtConfig({
  compatibilityDate: '2025-05-01',
  telemetry: false,
  ssr: false,
  modules: ['@nuxt/ui', '@vite-pwa/nuxt', '@nuxt/eslint'],
  css: ['~/assets/css/main.css'],

  app: {
    head: {
      meta: [
        { name: 'color-scheme', content: 'light dark' },
      ],
    },
  },

  runtimeConfig: {
    public: {
      defaultHostUrl: 'http://127.0.0.1:8787',
    },
  },

  pwa: {
    strategies: 'generateSW',
    registerType: 'autoUpdate',
    manifest: {
      name: 'Purrcy',
      short_name: 'Purrcy',
      description: 'Personal companion AI connected to your self-hosted Purrcy Host Node.',
      display: 'standalone',
      theme_color: '#10b981',
      background_color: '#0f172a',
      icons: [
        {
          src: '/icons/app-icon-192.png',
          sizes: '192x192',
          type: 'image/png',
        },
        {
          src: '/icons/app-icon-512.png',
          sizes: '512x512',
          type: 'image/png',
          purpose: 'any maskable',
        },
      ],
    },
    workbox: {
      globPatterns: ['**/*.{js,css,html,ico,png,svg,webp,woff2}'],
      navigateFallback: '/',
      navigateFallbackDenylist: [/^\/api\//, /^\/ws\//],
      runtimeCaching: [],
    },
    client: {
      installPrompt: true,
    },
    devOptions: {
      enabled: false,
    },
  },

  eslint: {
    config: {
      stylistic: false,
    },
  },
})
