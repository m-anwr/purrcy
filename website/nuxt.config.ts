export default defineNuxtConfig({
  compatibilityDate: '2025-05-01',
  telemetry: false,
  modules: ['@nuxt/ui', '@nuxt/content'],
  css: ['~/assets/css/main.css'],

  icon: {
    serverBundle: {
      collections: ['lucide', 'simple-icons'],
    },
    clientBundle: {
      scan: true,
    },
  },

  app: {
    head: {
      htmlAttrs: {
        lang: 'en',
      },
      titleTemplate: '%s · Purrcy',
      title: 'Purrcy — A proactive, private AI companion',
      meta: [
        {
          name: 'description',
          content:
            'Purrcy is a proactive, private AI companion running on your own Host Node (Linux, Apple Silicon macOS, or Windows via WSL2) and pairing with your browser and phone.',
        },
        { name: 'viewport', content: 'width=device-width, initial-scale=1' },
        { name: 'theme-color', content: '#faf8f5', media: '(prefers-color-scheme: light)' },
        { name: 'theme-color', content: '#141210', media: '(prefers-color-scheme: dark)' },
        { property: 'og:site_name', content: 'Purrcy' },
        { property: 'og:type', content: 'website' },
        { property: 'og:image', content: 'https://purrcy.ai/icons/app-icon-512.png' },
      ],
      link: [
        { rel: 'icon', type: 'image/png', sizes: '64x64', href: '/icons/app-icon-64.png' },
        { rel: 'apple-touch-icon', sizes: '180x180', href: '/icons/apple-touch-icon.png' },
      ],
    },
  },

  content: {
    experimental: {
      sqliteConnector: 'native',
    },
    build: {
      markdown: {
        toc: {
          depth: 3,
          searchDepth: 3,
        },
        highlight: {
          theme: {
            default: 'github-light',
            dark: 'github-dark',
          },
          langs: ['bash', 'sh', 'toml', 'json', 'yaml', 'kotlin', 'python', 'ts', 'html', 'ini'],
        },
      },
    },
  },

  nitro: {
    publicAssets: [
      {
        dir: '../web-client/public/mascot',
        baseURL: '/mascot',
        maxAge: 60 * 60 * 24 * 30,
      },
      {
        dir: '../web-client/public/icons',
        baseURL: '/icons',
        maxAge: 60 * 60 * 24 * 30,
      },
    ],
    prerender: {
      crawlLinks: true,
      routes: ['/', '/docs', '/docs/quick-start/host-node', '/docs/quick-start/android', '/404.html'],
    },
  },
  routeRules: {
    '/docs/quick-start/linux': { redirect: '/docs/quick-start/host-node' },
  },
})
