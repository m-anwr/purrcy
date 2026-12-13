import type { HealthResponse } from '../types/generated/types.gen'
import { fetchHostHealth } from '../utils/hostHealth'

export function useHostHealth(initialHostUrl: string) {
  const hostUrl = ref(initialHostUrl)
  const loading = ref(false)
  const health = ref<HealthResponse | null>(null)
  const error = ref<string | null>(null)

  async function checkHealth(): Promise<void> {
    loading.value = true
    error.value = null
    const result = await fetchHostHealth(hostUrl.value)
    if (result.ok) {
      health.value = result.health
    } else {
      health.value = null
      error.value = result.error
    }
    loading.value = false
  }

  return {
    hostUrl,
    loading,
    health,
    error,
    checkHealth,
  }
}
