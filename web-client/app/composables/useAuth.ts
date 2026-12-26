import { AuthClient, normalizeHostUrl, type StoredHostTokens } from '~/utils/authClient'

let singletonClient: AuthClient | null = null

export function useAuth() {
  const runtimeConfig = useRuntimeConfig()
  const activeHostUrl = useState<string>(
    'purrcy:activeHostUrl',
    () => runtimeConfig.public.defaultHostUrl,
  )
  const pairedDevice = useState<StoredHostTokens | null>('purrcy:pairedDevice', () => null)

  const syncFromStorage = () => {
    if (!singletonClient) return
    const storedHost = singletonClient.getActiveHostUrl()
    if (storedHost) {
      activeHostUrl.value = storedHost
    }
    pairedDevice.value = singletonClient.getTokens(activeHostUrl.value)
  }

  if (!singletonClient) {
    singletonClient = new AuthClient({
      onChange: syncFromStorage,
      onUnrecoverableAuth: (hostUrl: string) => {
        syncFromStorage()
        void navigateTo({
          path: '/pair',
          query: { host: hostUrl },
        })
      },
    })
    syncFromStorage()
    if (singletonClient.isNativeMode()) {
      void singletonClient.hydrateNativeAuth()
    }
  }

  const client = singletonClient

  const setHostUrl = (url: string) => {
    const normalized = normalizeHostUrl(url)
    activeHostUrl.value = normalized
    client.setActiveHostUrl(normalized)
    pairedDevice.value = client.getTokens(normalized)
  }

  const disconnectHost = () => {
    const current = activeHostUrl.value
    client.clearTokens(current)
    syncFromStorage()
    void navigateTo({
      path: '/pair',
      query: { host: current },
    })
  }

  return {
    client,
    activeHostUrl,
    pairedDevice,
    syncFromStorage,
    setHostUrl,
    disconnectHost,
  }
}
