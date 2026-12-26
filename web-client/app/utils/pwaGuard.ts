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
