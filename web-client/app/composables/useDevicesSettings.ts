import { ref, type ComputedRef, type Ref } from 'vue'
import type { DiagnosticsResponse, PairedDeviceInfo } from '../types/generated/types.gen'
import type { AuthClient } from '../utils/authClient'
import { updateHostUrlWithValidation } from '../utils/diagnosticsClient'
import type { HostHttpClient } from '../utils/hostHttpClient'

export interface UseDevicesSettingsOptions {
  activeHostUrl: Ref<string> | ComputedRef<string>
  isPaired: ComputedRef<boolean>
  client: AuthClient
  hostApi: HostHttpClient
  onHostUrlCommitted: (hostUrl: string) => void
}

export function useDevicesSettings(options: UseDevicesSettingsOptions) {
  const devices = ref<PairedDeviceInfo[]>([])
  const loading = ref(false)
  const revokingId = ref<string | null>(null)
  const pruningRevoked = ref(false)
  const errorMessage = ref<string | null>(null)

  const diagnostics = ref<DiagnosticsResponse | null>(null)
  const loadingDiagnostics = ref(false)
  const diagnosticsError = ref<string | null>(null)

  async function loadDevices() {
    if (!options.isPaired.value) {
      devices.value = []
      return
    }
    loading.value = true
    errorMessage.value = null
    try {
      devices.value = await options.client.listDevices(options.activeHostUrl.value)
    }
    catch (err) {
      errorMessage.value = err instanceof Error ? err.message : 'Unable to load Paired Devices'
    }
    finally {
      loading.value = false
    }
  }

  async function revokeDevice(deviceId: string) {
    revokingId.value = deviceId
    errorMessage.value = null
    try {
      await options.client.revokeDevice(options.activeHostUrl.value, deviceId)
      await loadDevices()
    }
    catch (err) {
      errorMessage.value = err instanceof Error ? err.message : 'Unable to revoke Paired Device'
    }
    finally {
      revokingId.value = null
    }
  }

  async function pruneRevoked() {
    pruningRevoked.value = true
    errorMessage.value = null
    try {
      await options.client.pruneRevokedDevices(options.activeHostUrl.value)
      await loadDevices()
    }
    catch (err) {
      errorMessage.value = err instanceof Error ? err.message : 'Unable to clear revoked devices'
    }
    finally {
      pruningRevoked.value = false
    }
  }

  async function loadDiagnostics() {
    if (!options.isPaired.value) {
      diagnostics.value = null
      return
    }
    loadingDiagnostics.value = true
    diagnosticsError.value = null
    try {
      diagnostics.value = await options.hostApi.getDiagnostics()
    }
    catch (err) {
      diagnosticsError.value = err instanceof Error ? err.message : 'Unable to load Host Node diagnostics'
    }
    finally {
      loadingDiagnostics.value = false
    }
  }

  async function refreshAll() {
    await Promise.all([loadDiagnostics(), loadDevices()])
  }

  async function updateHostUrl(nextUrl: string): Promise<{ ok: boolean, error?: string }> {
    const result = await updateHostUrlWithValidation({
      client: options.client,
      currentHostUrl: options.activeHostUrl.value,
      nextHostUrl: nextUrl,
    })
    if (!result.ok) {
      return { ok: false, error: result.error }
    }
    options.onHostUrlCommitted(result.hostUrl)
    diagnostics.value = result.diagnostics
    diagnosticsError.value = null
    await loadDevices()
    return { ok: true }
  }

  return {
    devices,
    loading,
    revokingId,
    pruningRevoked,
    errorMessage,
    diagnostics,
    loadingDiagnostics,
    diagnosticsError,
    loadDevices,
    revokeDevice,
    pruneRevoked,
    loadDiagnostics,
    refreshAll,
    updateHostUrl,
  }
}
