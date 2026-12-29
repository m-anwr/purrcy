import { afterEach, describe, expect, it, vi } from 'vitest'
import { AuthClient } from '../app/utils/authClient'
import type { NativeBridge } from '../app/utils/nativeBridge'
import { syncPushHostAccessToken } from '../app/utils/pushNotifications'

vi.mock('../app/utils/pushNotifications', () => ({
  syncPushHostAccessToken: vi.fn(async () => {}),
}))

function createSpyStorage(): Storage {
  const store = new Map<string, string>()
  return {
    get length() {
      return store.size
    },
    clear: vi.fn(() => store.clear()),
    getItem: vi.fn((k: string) => store.get(k) ?? null),
    key: vi.fn((i: number) => Array.from(store.keys())[i] ?? null),
    removeItem: vi.fn((k: string) => {
      store.delete(k)
    }),
    setItem: vi.fn((k: string, v: string) => {
      store.set(k, v)
    }),
  }
}

function createMockNativeBridge() {
  return {
    getAuthState: vi.fn(async () => ({
      paired: true,
      hostUrl: 'https://host.example',
      deviceId: 'dev_android_1',
      deviceName: 'Pixel 9',
      accessToken: 'native-jwt-1',
      expiresAt: Date.now() + 60_000,
    })),
    getAccessToken: vi.fn(async () => 'native-jwt-1'),
    refreshTokens: vi.fn(async () => ({
      hostUrl: 'https://host.example',
      deviceId: 'dev_android_1',
      deviceName: 'Pixel 9',
      accessToken: 'native-jwt-2',
      expiresAt: Date.now() + 120_000,
    })),
    pair: vi.fn(async (hostUrl: string, _code: string, deviceName: string) => ({
      ok: true as const,
      tokens: {
        hostUrl,
        deviceId: 'dev_android_new',
        deviceName,
        accessToken: 'native-jwt-paired',
        expiresAt: Date.now() + 60_000,
      },
    })),
    disconnect: vi.fn(async () => {}),
  } as unknown as NativeBridge
}

describe('AuthClient Android native delegation', () => {
  afterEach(() => {
    vi.clearAllMocks()
  })

  it('hydrates auth state from nativeBridge without touching localStorage or IndexedDB push sync', async () => {
    const storage = createSpyStorage()
    const bridge = createMockNativeBridge()
    const onChange = vi.fn()
    const client = new AuthClient({ storage, nativeBridge: bridge, onChange })

    const hydrated = await client.hydrateNativeAuth()

    expect(hydrated).toMatchObject({
      hostUrl: 'https://host.example',
      deviceId: 'dev_android_1',
      deviceName: 'Pixel 9',
      accessToken: 'native-jwt-1',
      refreshToken: '',
    })
    expect(client.getActiveHostUrl()).toBe('https://host.example')
    expect(client.getTokens('https://host.example')?.deviceId).toBe('dev_android_1')
    expect(storage.getItem).not.toHaveBeenCalled()
    expect(storage.setItem).not.toHaveBeenCalled()
    expect(syncPushHostAccessToken).not.toHaveBeenCalled()
    expect(onChange).toHaveBeenCalled()
  })

  it('delegates pair() to nativeBridge without calling fetch or localStorage', async () => {
    const storage = createSpyStorage()
    const bridge = createMockNativeBridge()
    const mockFetch = vi.fn()
    const client = new AuthClient({ storage, fetchFn: mockFetch, nativeBridge: bridge })

    const result = await client.pair('https://host.example/', 'ABCD-1234', 'Pixel 9')

    expect(result.ok).toBe(true)
    expect(bridge.pair).toHaveBeenCalledWith('https://host.example', 'ABCD-1234', 'Pixel 9')
    expect(mockFetch).not.toHaveBeenCalled()
    expect(storage.getItem).not.toHaveBeenCalled()
    expect(storage.setItem).not.toHaveBeenCalled()
    expect(syncPushHostAccessToken).not.toHaveBeenCalled()
  })

  it('delegates getAccessToken() and 401 refreshSingleFlight() to nativeBridge without calling /api/auth/refresh', async () => {
    const storage = createSpyStorage()
    const bridge = createMockNativeBridge()
    const fetchCalls: Array<{ url: string; auth: string | null }> = []
    const mockFetch = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const url = String(input)
      const headers = new Headers(init?.headers)
      fetchCalls.push({ url, auth: headers.get('Authorization') })
      if (fetchCalls.length === 1) {
        return new Response('expired', { status: 401 })
      }
      return new Response(JSON.stringify({ ok: true }), { status: 200 })
    })

    const client = new AuthClient({ storage, fetchFn: mockFetch, nativeBridge: bridge })
    await client.hydrateNativeAuth()

    const resp = await client.authorizedFetch('https://host.example', '/api/diagnostics')

    expect(resp.status).toBe(200)
    expect(bridge.getAccessToken).toHaveBeenCalledTimes(1)
    expect(bridge.refreshTokens).toHaveBeenCalledTimes(1)
    expect(fetchCalls).toEqual([
      { url: 'https://host.example/api/diagnostics', auth: 'Bearer native-jwt-1' },
      { url: 'https://host.example/api/diagnostics', auth: 'Bearer native-jwt-2' },
    ])
    expect(fetchCalls.some((c) => c.url.includes('/api/auth/refresh'))).toBe(false)
    expect(storage.getItem).not.toHaveBeenCalled()
    expect(storage.setItem).not.toHaveBeenCalled()
    expect(syncPushHostAccessToken).not.toHaveBeenCalled()
  })

  it('delegates clearTokens() to nativeBridge.disconnect() without touching localStorage or IndexedDB', async () => {
    const storage = createSpyStorage()
    const bridge = createMockNativeBridge()
    const client = new AuthClient({ storage, nativeBridge: bridge })
    await client.hydrateNativeAuth()

    client.clearTokens('https://host.example')

    expect(bridge.disconnect).toHaveBeenCalledTimes(1)
    expect(client.getTokens('https://host.example')).toBeNull()
    expect(storage.getItem).not.toHaveBeenCalled()
    expect(storage.setItem).not.toHaveBeenCalled()
    expect(syncPushHostAccessToken).not.toHaveBeenCalled()
  })

  it('calls onUnrecoverableAuth when nativeBridge.refreshTokens() returns null and native state is unpaired', async () => {
    const storage = createSpyStorage()
    const bridge = createMockNativeBridge()
    vi.mocked(bridge.refreshTokens).mockResolvedValueOnce(null)
    const onUnrecoverableAuth = vi.fn()
    const client = new AuthClient({
      storage,
      nativeBridge: bridge,
      onUnrecoverableAuth,
    })
    await client.hydrateNativeAuth()

    // Simulate Kotlin clearing credentials after HTTP 401
    vi.mocked(bridge.getAuthState).mockResolvedValueOnce({
      paired: false,
      hostUrl: null,
      deviceId: null,
      deviceName: null,
      accessToken: null,
      expiresAt: null,
    })

    const refreshed = await client.refreshSingleFlight('https://host.example')

    expect(refreshed).toBeNull()
    expect(onUnrecoverableAuth).toHaveBeenCalledWith('https://host.example')
    expect(client.getTokens('https://host.example')).toBeNull()
  })

  it('preserves paired state when nativeBridge.refreshTokens() returns null transiently while still paired', async () => {
    const storage = createSpyStorage()
    const bridge = createMockNativeBridge()
    vi.mocked(bridge.refreshTokens).mockResolvedValueOnce(null)
    const onUnrecoverableAuth = vi.fn()
    const client = new AuthClient({
      storage,
      nativeBridge: bridge,
      onUnrecoverableAuth,
    })
    await client.hydrateNativeAuth()

    // Kotlin keeps credentials on IOException / 502 / 503, so getAuthState() remains paired: true
    const refreshed = await client.refreshSingleFlight('https://host.example')

    expect(refreshed).toBeNull()
    expect(onUnrecoverableAuth).not.toHaveBeenCalled()
    expect(client.getTokens('https://host.example')?.deviceId).toBe('dev_android_1')
  })

  it('keeps paired state when native getAuthState returns paired: true with null accessToken', async () => {
    const storage = createSpyStorage()
    const bridge = createMockNativeBridge()
    vi.mocked(bridge.getAuthState).mockResolvedValueOnce({
      paired: true,
      hostUrl: 'https://host.example',
      deviceId: 'dev_android_cold',
      deviceName: 'Pixel 9',
      accessToken: null,
      expiresAt: null,
    })
    vi.mocked(bridge.getAccessToken).mockResolvedValueOnce('fresh-cold-jwt')

    const client = new AuthClient({ storage, nativeBridge: bridge })
    const hydrated = await client.hydrateNativeAuth()

    expect(hydrated).toMatchObject({
      hostUrl: 'https://host.example',
      deviceId: 'dev_android_cold',
      accessToken: 'fresh-cold-jwt',
    })
    expect(bridge.getAccessToken).toHaveBeenCalledTimes(1)
  })

  it('ignores clearTokens() for a non-matching host URL in native mode', async () => {
    const storage = createSpyStorage()
    const bridge = createMockNativeBridge()
    const client = new AuthClient({ storage, nativeBridge: bridge })
    await client.hydrateNativeAuth()

    client.clearTokens('https://other-host.example')

    expect(bridge.disconnect).not.toHaveBeenCalled()
    expect(client.getTokens('https://host.example')?.deviceId).toBe('dev_android_1')
  })
})
