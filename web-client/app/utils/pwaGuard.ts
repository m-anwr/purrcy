import { isAndroidNative } from './nativeBridge'

/**
 * Inside the Android WebViewAssetLoader shell, PWA Service Worker registration
 * and Web Push SW messaging are disabled (ADR-0019).
 */
export function shouldRegisterServiceWorker(
  win?: Window,
  nav?: Navigator,
): boolean {
  if (isAndroidNative(win)) {
    return false
  }
  const targetNav = nav ?? (typeof navigator !== 'undefined' ? navigator : undefined)
  return Boolean(targetNav && 'serviceWorker' in targetNav)
}

export function canUseServiceWorkerPush(
  win?: Window,
  nav?: Navigator,
): boolean {
  return shouldRegisterServiceWorker(win, nav)
}

export async function registerServiceWorkerIfAllowed(
  options: {
    swUrl?: string
    scope?: string
    win?: Window
    nav?: Navigator
  } = {},
): Promise<ServiceWorkerRegistration | null> {
  if (!shouldRegisterServiceWorker(options.win, options.nav)) {
    return null
  }
  const targetNav = options.nav ?? navigator
  return await targetNav.serviceWorker.register(options.swUrl ?? '/sw.js', {
    scope: options.scope ?? '/',
  })
}
