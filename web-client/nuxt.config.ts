export default defineNuxtConfig({
  compatibilityDate: '2025-05-01',
  telemetry: false,
  ssr: false,
  experimental: {
    entryImportMap: false,
    emitRouteChunkError: 'automatic-immediate',
  },
  modules: ['@nuxt/ui', '@comark/vue', '@vite-pwa/nuxt', '@nuxt/eslint'],
  css: ['~/assets/css/main.css'],

  app: {
    head: {
      htmlAttrs: {
        lang: 'en',
      },
      title: 'Purrcy',
      meta: [
        {
          name: 'description',
          content: 'Personal companion AI connected to your self-hosted Purrcy Host Node.',
        },
        {
          name: 'viewport',
          content: 'width=device-width, initial-scale=1, viewport-fit=cover',
        },
        { name: 'color-scheme', content: 'light dark' },
        {
          name: 'theme-color',
          content: '#f8fafc',
          media: '(prefers-color-scheme: light)',
        },
        {
          name: 'theme-color',
          content: '#020617',
          media: '(prefers-color-scheme: dark)',
        },
        { name: 'mobile-web-app-capable', content: 'yes' },
        { name: 'apple-mobile-web-app-capable', content: 'yes' },
        { name: 'apple-mobile-web-app-title', content: 'Purrcy' },
        { name: 'apple-mobile-web-app-status-bar-style', content: 'default' },
      ],
      link: [
        { rel: 'manifest', href: '/manifest.webmanifest' },
        { rel: 'icon', type: 'image/png', sizes: '64x64', href: '/icons/app-icon-64.png' },
        { rel: 'apple-touch-icon', sizes: '180x180', href: '/icons/apple-touch-icon.png' },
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
    injectRegister: false,
    registerWebManifestInRouteRules: true,
    manifest: {
      id: '/',
      name: 'Purrcy',
      short_name: 'Purrcy',
      description: 'Personal companion AI connected to your self-hosted Purrcy Host Node.',
      start_url: '/',
      scope: '/',
      display: 'standalone',
      display_override: ['standalone', 'minimal-ui'],
      theme_color: '#10b981',
      background_color: '#0f172a',
      categories: ['productivity', 'utilities'],
      icons: [
        {
          src: '/icons/app-icon-192.png',
          sizes: '192x192',
          type: 'image/png',
          purpose: 'any',
        },
        {
          src: '/icons/app-icon-512.png',
          sizes: '512x512',
          type: 'image/png',
          purpose: 'any',
        },
        {
          src: '/icons/app-icon-maskable-192.png',
          sizes: '192x192',
          type: 'image/png',
          purpose: 'maskable',
        },
        {
          src: '/icons/app-icon-maskable-512.png',
          sizes: '512x512',
          type: 'image/png',
          purpose: 'maskable',
        },
      ],
    },
    workbox: {
      importScripts: ['push-sw.js'],
      globPatterns: ['**/*.{js,css,html,ico,png,svg,webp,woff2}'],
      globIgnores: [
        '**/node_modules/**/*',
        'sw.js',
        'workbox-*.js',
        '**/200.html',
        '**/404.html',
      ],
      navigateFallback: null,
      cleanupOutdatedCaches: true,
      clientsClaim: true,
      skipWaiting: true,
      runtimeCaching: [
        {
          urlPattern: ({ request }) => request.mode === 'navigate',
          handler: 'NetworkFirst',
          options: {
            cacheName: 'purrcy-pages',
            networkTimeoutSeconds: 3,
            cacheableResponse: {
              statuses: [200],
            },
          },
        },
      ],
    },
    client: {
      registerPlugin: false,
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
