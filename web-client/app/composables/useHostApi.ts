import { inject, type InjectionKey } from 'vue'
import { createHostHttpClient, type HostHttpClient } from '../utils/hostHttpClient'

export const HOST_HTTP_CLIENT_KEY: InjectionKey<HostHttpClient> = Symbol('purrcy.hostHttpClient')

/**
 * Resolve the active Host Node HTTP client: prefers an injected test/ancestor
 * adapter via Vue 3.5 InjectionKey, falling back to useAuth().
 */
export function useHostApi(): HostHttpClient {
  const injected = inject(HOST_HTTP_CLIENT_KEY, null)
  if (injected !== null) {
    return injected
  }
  const { activeHostUrl, client } = useAuth()
  return createHostHttpClient(
    () => activeHostUrl.value,
    (hostUrl, path, init) => client.authorizedFetch(hostUrl, path, init),
  )
}
