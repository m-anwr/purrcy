const RELOAD_STORAGE_KEY = 'purrcy:chunk-reload-ts'
const RELOAD_COOLDOWN_MS = 10_000

export default defineNuxtPlugin((nuxtApp) => {
  nuxtApp.hook('app:chunkError', () => {
    try {
      const last = Number(window.sessionStorage.getItem(RELOAD_STORAGE_KEY) ?? '0')
      const now = Date.now()
      if (now - last > RELOAD_COOLDOWN_MS) {
        window.sessionStorage.setItem(RELOAD_STORAGE_KEY, String(now))
        window.location.reload()
      }
    } catch {
      // Ignore storage access failures in restricted browsing modes
    }
  })
})
