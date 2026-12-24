import type {
  DeviceListResponse,
  DevicePruneResponse,
  DeviceRevokeResponse,
  PairedDeviceInfo,
  TokenResponse,
} from '../types/generated/types.gen'
import type { FetchLike } from './hostHealth'
import { getPairingErrorHint } from './pairing'
import { syncPushHostAccessToken } from './pushNotifications'

const STORAGE_HOSTS_KEY = 'purrcy.auth.hosts'
const STORAGE_ACTIVE_HOST_KEY = 'purrcy.auth.activeHost'

export interface StoredHostTokens {
  hostUrl: string
  deviceId: string
  deviceName: string
  accessToken: string
  refreshToken: string
  expiresAt: number
}

export type PairResult =
  | { ok: true; tokens: StoredHostTokens }
  | { ok: false; status: number; hint: string }

export interface AuthClientOptions {
  storage?: Storage
  fetchFn?: FetchLike
  onUnrecoverableAuth?: (hostUrl: string) => void
  onChange?: () => void
}

export function normalizeHostUrl(hostUrl: string): string {
  return hostUrl.trim().replace(/\/+$/, '')
}

export class AuthClient {
  private readonly storage: Storage | null
  private readonly fetchFn: FetchLike
  private readonly onUnrecoverableAuth?: (hostUrl: string) => void
  private readonly onChange?: () => void
  private readonly refreshInFlight = new Map<string, Promise<StoredHostTokens | null>>()

  constructor(options: AuthClientOptions = {}) {
    this.storage =
      options.storage ?? (typeof localStorage !== 'undefined' ? localStorage : null)
    this.fetchFn =
      options.fetchFn ?? ((input, init) => globalThis.fetch(input, init))
    this.onUnrecoverableAuth = options.onUnrecoverableAuth
    this.onChange = options.onChange
  }

  private readHostMap(): Record<string, StoredHostTokens> {
    if (!this.storage) return {}
    const raw = this.storage.getItem(STORAGE_HOSTS_KEY)
    if (!raw) return {}
    try {
      const parsed = JSON.parse(raw) as unknown
      if (parsed && typeof parsed === 'object') {
        return parsed as Record<string, StoredHostTokens>
      }
    } catch {
      return {}
    }
    return {}
  }

  private writeHostMap(map: Record<string, StoredHostTokens>): void {
    if (!this.storage) return
    this.storage.setItem(STORAGE_HOSTS_KEY, JSON.stringify(map))
    this.onChange?.()
  }

  getActiveHostUrl(): string | null {
    if (!this.storage) return null
    return this.storage.getItem(STORAGE_ACTIVE_HOST_KEY)
  }

  setActiveHostUrl(hostUrl: string): void {
    if (!this.storage) return
    this.storage.setItem(STORAGE_ACTIVE_HOST_KEY, normalizeHostUrl(hostUrl))
    this.onChange?.()
  }

  getTokens(hostUrl: string): StoredHostTokens | null {
    const normalized = normalizeHostUrl(hostUrl)
    const map = this.readHostMap()
    return map[normalized] ?? null
  }

  saveTokens(hostUrl: string, response: TokenResponse): StoredHostTokens {
    const normalized = normalizeHostUrl(hostUrl)
    const stored: StoredHostTokens = {
      hostUrl: normalized,
      deviceId: response.device_id,
      deviceName: response.device_name,
      accessToken: response.access_token,
      refreshToken: response.refresh_token,
      expiresAt: Date.now() + response.expires_in * 1000,
    }
    const map = this.readHostMap()
    map[normalized] = stored
    this.writeHostMap(map)
    this.setActiveHostUrl(normalized)
    void syncPushHostAccessToken(normalized, response.access_token, this.storage)
    return stored
  }

  clearTokens(hostUrl: string): void {
    const normalized = normalizeHostUrl(hostUrl)
    const map = this.readHostMap()
    if (normalized in map) {
      const rest: Record<string, StoredHostTokens> = {}
      for (const [key, value] of Object.entries(map)) {
        if (key !== normalized) {
          rest[key] = value
        }
      }
      this.writeHostMap(rest)
    }
    void syncPushHostAccessToken(normalized, null, this.storage)
  }

  migrateHostUrl(
    oldHostUrl: string,
    newHostUrl: string,
    overrideTokens?: Partial<Pick<StoredHostTokens, 'accessToken' | 'refreshToken' | 'expiresAt'>>,
  ): StoredHostTokens | null {
    const oldNorm = normalizeHostUrl(oldHostUrl)
    const newNorm = normalizeHostUrl(newHostUrl)
    const map = this.readHostMap()
    const existing = map[oldNorm]
    if (!existing) {
      return null
    }
    const migrated: StoredHostTokens = {
      ...existing,
      ...overrideTokens,
      hostUrl: newNorm,
    }
    const nextMap: Record<string, StoredHostTokens> = {}
    for (const [key, value] of Object.entries(map)) {
      if (key !== oldNorm) {
        nextMap[key] = value
      }
    }
    nextMap[newNorm] = migrated
    this.writeHostMap(nextMap)
    this.setActiveHostUrl(newNorm)
    return migrated
  }

  async pair(hostUrl: string, code: string, deviceName: string): Promise<PairResult> {
    const normalized = normalizeHostUrl(hostUrl)
    try {
      const response = await this.fetchFn(`${normalized}/api/auth/pair`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'application/json',
        },
        body: JSON.stringify({
          code: code.trim(),
          device_name: deviceName.trim(),
        }),
      })

      if (!response.ok) {
        return {
          ok: false,
          status: response.status,
          hint: getPairingErrorHint(response.status),
        }
      }

      const payload = (await response.json()) as TokenResponse
      const tokens = this.saveTokens(normalized, payload)
      return { ok: true, tokens }
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Unable to reach Host Node'
      return {
        ok: false,
        status: 0,
        hint: `Unable to reach Host Node (${message}). Verify the Host Node URL and try again.`,
      }
    }
  }

  /**
   * Serialize POST /api/auth/refresh through a single-flight promise mutex per host
   * so concurrent REST and WebSocket callers never trigger false reuse revocation.
   */
  refreshSingleFlight(hostUrl: string): Promise<StoredHostTokens | null> {
    const normalized = normalizeHostUrl(hostUrl)
    const existing = this.refreshInFlight.get(normalized)
    if (existing) {
      return existing
    }

    const promise = this.performRefresh(normalized).finally(() => {
      this.refreshInFlight.delete(normalized)
    })
    this.refreshInFlight.set(normalized, promise)
    return promise
  }

  private async performRefresh(normalizedHost: string): Promise<StoredHostTokens | null> {
    const current = this.getTokens(normalizedHost)
    if (!current?.refreshToken) {
      this.clearTokens(normalizedHost)
      this.onUnrecoverableAuth?.(normalizedHost)
      return null
    }

    try {
      const response = await this.fetchFn(`${normalizedHost}/api/auth/refresh`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'application/json',
        },
        body: JSON.stringify({ refresh_token: current.refreshToken }),
      })

      if (!response.ok) {
        if (response.status === 401) {
          this.clearTokens(normalizedHost)
          this.onUnrecoverableAuth?.(normalizedHost)
        }
        return null
      }

      const payload = (await response.json()) as TokenResponse
      return this.saveTokens(normalizedHost, payload)
    } catch {
      return null
    }
  }

  async authorizedFetch(
    hostUrl: string,
    path: string,
    init: RequestInit = {},
  ): Promise<Response> {
    const normalized = normalizeHostUrl(hostUrl)
    const current = this.getTokens(normalized)
    if (!current) {
      this.onUnrecoverableAuth?.(normalized)
      return new Response(JSON.stringify({ detail: 'Not paired' }), { status: 401 })
    }

    const makeHeaders = (token: string): Headers => {
      const headers = new Headers(init.headers)
      headers.set('Authorization', `Bearer ${token}`)
      if (!headers.has('Accept')) {
        headers.set('Accept', 'application/json')
      }
      return headers
    }

    const firstResp = await this.fetchFn(`${normalized}${path}`, {
      ...init,
      headers: makeHeaders(current.accessToken),
    })

    if (firstResp.status !== 401) {
      return firstResp
    }

    const refreshed = await this.refreshSingleFlight(normalized)
    if (!refreshed) {
      return firstResp
    }

    const retryResp = await this.fetchFn(`${normalized}${path}`, {
      ...init,
      headers: makeHeaders(refreshed.accessToken),
    })

    if (retryResp.status === 401) {
      this.clearTokens(normalized)
      this.onUnrecoverableAuth?.(normalized)
    }

    return retryResp
  }

  async listDevices(hostUrl: string): Promise<PairedDeviceInfo[]> {
    const response = await this.authorizedFetch(hostUrl, '/api/auth/devices', {
      method: 'GET',
    })
    if (!response.ok) {
      throw new Error(`Failed to load Paired Devices (HTTP ${response.status})`)
    }
    const data = (await response.json()) as DeviceListResponse
    return data.devices
  }

  async revokeDevice(hostUrl: string, deviceId: string): Promise<DeviceRevokeResponse> {
    const response = await this.authorizedFetch(
      hostUrl,
      `/api/auth/devices/${encodeURIComponent(deviceId)}`,
      { method: 'DELETE' },
    )
    if (!response.ok) {
      throw new Error(`Failed to revoke Paired Device (HTTP ${response.status})`)
    }
    const result = (await response.json()) as DeviceRevokeResponse
    const current = this.getTokens(hostUrl)
    if (current && current.deviceId === deviceId) {
      this.clearTokens(hostUrl)
      this.onUnrecoverableAuth?.(normalizeHostUrl(hostUrl))
    }
    return result
  }

  async pruneRevokedDevices(hostUrl: string): Promise<DevicePruneResponse> {
    const response = await this.authorizedFetch(
      hostUrl,
      '/api/auth/devices/revoked',
      { method: 'DELETE' },
    )
    if (!response.ok) {
      throw new Error(`Failed to clear revoked devices (HTTP ${response.status})`)
    }
    return (await response.json()) as DevicePruneResponse
  }
}
