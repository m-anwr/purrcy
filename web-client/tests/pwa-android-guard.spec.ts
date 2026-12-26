import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { canUseServiceWorkerPush, shouldRegisterServiceWorker } from '../app/utils/pwaGuard'

const webClientRoot = resolve(import.meta.dirname, '..')

describe('PWA Service Worker Android guard', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('disables service worker registration and push SW access when purrcyNative is present', () => {
    const fakeWin = {
      purrcyNative: { postMessage: vi.fn(), onmessage: null },
    } as unknown as Window
    const fakeNav = { serviceWorker: {} } as unknown as Navigator

    expect(shouldRegisterServiceWorker(fakeWin, fakeNav)).toBe(false)
    expect(canUseServiceWorkerPush(fakeWin, fakeNav)).toBe(false)
  })

  it('allows service worker registration and push SW access in a regular browser', () => {
    const fakeWin = {} as unknown as Window
    const fakeNav = { serviceWorker: {} } as unknown as Navigator

    expect(shouldRegisterServiceWorker(fakeWin, fakeNav)).toBe(true)
    expect(canUseServiceWorkerPush(fakeWin, fakeNav)).toBe(true)
  })

  it('disables @vite-pwa/nuxt auto-registerPlugin so pwa-register.client.ts guards registration', () => {
    const nuxtConfig = readFileSync(resolve(webClientRoot, 'nuxt.config.ts'), 'utf-8')
    expect(nuxtConfig).toContain('injectRegister: false')
    expect(nuxtConfig).toContain('registerPlugin: false')
  })
})
