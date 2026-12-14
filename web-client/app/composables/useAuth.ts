import { AuthClient, normalizeHostUrl, type StoredHostTokens } from '~/utils/authClient'

let singletonClient: AuthClient | null = null

export function useAuth() {
  const runtimeConfig = useRuntimeConfig()
  const activeHostUrl = useState<string>(
    'purrcy:activeHostUrl',
    () => runtimeConfig.public.defaultHostUrl,
  )
  const session = useState<StoredHostTokens | null>('purrcy:authSession', () => null)

  const syncFromStorage = () => {
    if (!singletonClient) return
    const storedHost = singletonClient.getActiveHostUrl()
    if (storedHost) {
      activeHostUrl.value = storedHost
    }
    session.value = singletonClient.getTokens(activeHostUrl.value)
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
  }

  const client = singletonClient

  const setHostUrl = (url: string) => {
    const normalized = normalizeHostUrl(url)
    activeHostUrl.value = normalized
    client.setActiveHostUrl(normalized)
    session.value = client.getTokens(normalized)
  }

  const disconnectHost = () => {
    client.clearTokens(activeHostUrl.value)
    session.value = null
  }

  return {
    client,
    activeHostUrl,
    session,
    syncFromStorage,
    setHostUrl,
    disconnectHost,
  }
}
