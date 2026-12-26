import { nextTick, reactive, ref } from 'vue'
import { isAndroidNative } from '~/utils/nativeBridge'
import { registerServiceWorkerIfAllowed, shouldRegisterServiceWorker } from '~/utils/pwaGuard'

interface UserChoice {
  outcome: 'accepted' | 'dismissed'
  platform: string
}

interface BeforeInstallPromptEvent extends Event {
  prompt: () => void
  userChoice: Promise<UserChoice>
}

export default defineNuxtPlugin({
  name: 'purrcy:pwa-register',
  enforce: 'post',
  setup(nuxtApp) {
    const registrationError = ref(false)
    const swActivated = ref(false)
    const showInstallPrompt = ref(false)
    const isPWAInstalled = ref(false)
    const offlineReady = ref(false)
    const needRefresh = ref(false)
    let swRegistration: ServiceWorkerRegistration | undefined

    if (!shouldRegisterServiceWorker()) {
      const nativeShell = isAndroidNative()
      return {
        provide: {
          pwa: reactive({
            isInstalled: nativeShell,
            isPWAInstalled: ref(nativeShell),
            showInstallPrompt: ref(false),
            cancelInstall: () => {},
            install: () => Promise.resolve(undefined),
            swActivated,
            registrationError,
            offlineReady,
            needRefresh,
            updateServiceWorker: () => Promise.resolve(),
            cancelPrompt: () => Promise.resolve(),
            getSWRegistration: () => undefined,
          }),
        },
      }
    }

    const ua = navigator.userAgent
    const ios = /iPhone|iPad|iPod/.test(ua)
    const standalone = window.matchMedia('(display-mode: standalone)').matches
    const isInstalled = Boolean(standalone || (ios && !/Safari/.test(ua)))
    isPWAInstalled.value = isInstalled

    window.matchMedia('(display-mode: standalone)').addEventListener('change', (e) => {
      if (!isPWAInstalled.value && e.matches) {
        isPWAInstalled.value = true
      }
    })

    if (!import.meta.dev) {
      const swUrl = '/sw.js'
      void registerServiceWorkerIfAllowed({ swUrl, scope: '/' })
        .then((registration) => {
          if (!registration) return
          swRegistration = registration
          void nuxtApp.hooks.callHook('service-worker:registered', { url: swUrl, registration })
          if (registration.active?.state === 'activated') {
            swActivated.value = true
            void nuxtApp.hooks.callHook('service-worker:activated', { url: swUrl, registration })
          } else if (registration.installing) {
            registration.installing.addEventListener('statechange', (event) => {
              const sw = event.target as ServiceWorker | null
              swActivated.value = sw?.state === 'activated'
              if (swActivated.value) {
                void nuxtApp.hooks.callHook('service-worker:activated', { url: swUrl, registration })
              }
            })
          }
        })
        .catch((error: unknown) => {
          registrationError.value = true
          void nuxtApp.hooks.callHook('service-worker:registration-failed', { error })
        })
    }

    let deferredPrompt: BeforeInstallPromptEvent | undefined
    const onBeforeInstallPrompt = (e: Event) => {
      e.preventDefault()
      deferredPrompt = e as BeforeInstallPromptEvent
      showInstallPrompt.value = true
    }
    window.addEventListener('beforeinstallprompt', onBeforeInstallPrompt)
    window.addEventListener('appinstalled', () => {
      deferredPrompt = undefined
      showInstallPrompt.value = false
      isPWAInstalled.value = true
    })

    const install = async (): Promise<UserChoice | undefined> => {
      if (!showInstallPrompt.value || !deferredPrompt) {
        showInstallPrompt.value = false
        return undefined
      }
      showInstallPrompt.value = false
      await nextTick()
      deferredPrompt.prompt()
      return await deferredPrompt.userChoice
    }

    const cancelInstall = () => {
      deferredPrompt = undefined
      showInstallPrompt.value = false
      window.removeEventListener('beforeinstallprompt', onBeforeInstallPrompt)
    }

    const updateServiceWorker = async (reloadPage?: boolean) => {
      await swRegistration?.update()
      if (reloadPage) {
        window.location.reload()
      }
    }

    const cancelPrompt = async () => {
      offlineReady.value = false
      needRefresh.value = false
    }

    return {
      provide: {
        pwa: reactive({
          isInstalled,
          isPWAInstalled,
          showInstallPrompt,
          cancelInstall,
          install,
          swActivated,
          registrationError,
          offlineReady,
          needRefresh,
          updateServiceWorker,
          cancelPrompt,
          getSWRegistration: () => swRegistration,
        }),
      },
    }
  },
})
