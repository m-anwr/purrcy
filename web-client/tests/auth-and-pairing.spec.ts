import { describe, expect, it, vi } from 'vitest'
import { AuthClient } from '../app/utils/authClient'
import {
  getPairingErrorHint,
  parseAndStripPairingFragment,
  parsePairingQrPayload,
} from '../app/utils/pairing'

class MemoryStorage implements Storage {
  private store = new Map<string, string>()

  get length(): number {
    return this.store.size
  }

  clear(): void {
    this.store.clear()
  }

  getItem(key: string): string | null {
    return this.store.get(key) ?? null
  }

  key(index: number): string | null {
    return Array.from(this.store.keys())[index] ?? null
  }

  removeItem(key: string): void {
    this.store.delete(key)
  }

  setItem(key: string, value: string): void {
    this.store.set(key, value)
  }
}

describe('parseAndStripPairingFragment', () => {
  it('extracts host and code from URL fragment and immediately strips hash via replaceState', () => {
    const replaceState = vi.fn()
    const parsed = parseAndStripPairingFragment(
      {
        pathname: '/pair',
        search: '',
        hash: '#host=https%3A%2F%2Fnode.example.com&code=AB12-CD34',
      },
      { replaceState },
    )

    expect(parsed).toEqual({
      hostUrl: 'https://node.example.com',
      code: 'AB12-CD34',
    })
    expect(replaceState).toHaveBeenCalledTimes(1)
    expect(replaceState).toHaveBeenCalledWith(null, '', '/pair')
  })

  it('does not call replaceState when there is no fragment', () => {
    const replaceState = vi.fn()
    const parsed = parseAndStripPairingFragment(
      { pathname: '/pair', search: '?host=http://127.0.0.1:8787', hash: '' },
      { replaceState },
    )

    expect(parsed).toEqual({ hostUrl: null, code: null })
    expect(replaceState).not.toHaveBeenCalled()
  })

  it('extracts confirmed=1 flag from fragment and strips it with the hash', () => {
    const replaceState = vi.fn()
    const parsed = parseAndStripPairingFragment(
      {
        pathname: '/pair',
        search: '',
        hash: '#host=https%3A%2F%2Fnode.example.com&code=AB12-CD34&confirmed=1',
      },
      { replaceState },
    )

    expect(parsed).toEqual({
      hostUrl: 'https://node.example.com',
      code: 'AB12-CD34',
      replaceConfirmed: true,
    })
    expect(replaceState).toHaveBeenCalledWith(null, '', '/pair')
  })

  it('returns actionable error hints for 401, 410, and 429', () => {
    expect(getPairingErrorHint(401)).toContain('Invalid Pairing Code')
    expect(getPairingErrorHint(410)).toContain('expired')
    expect(getPairingErrorHint(429)).toContain('Too many')
  })
})

describe('AuthClient', () => {
  it('persists per-host tokens in localStorage on successful pairing', async () => {
    const storage = new MemoryStorage()
    const mockFetch = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          device_id: 'dev_123',
          device_name: 'My Laptop',
          access_token: 'jwt-1',
          refresh_token: 'ref-1',
          token_type: 'Bearer',
          expires_in: 900,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )

    const client = new AuthClient({ storage, fetchFn: mockFetch })
    const result = await client.pair('https://host-a.example/', 'ABCD-EFGH', 'My Laptop')

    expect(result.ok).toBe(true)
    expect(client.getActiveHostUrl()).toBe('https://host-a.example')
    expect(client.getTokens('https://host-a.example')).toMatchObject({
      deviceId: 'dev_123',
      deviceName: 'My Laptop',
      accessToken: 'jwt-1',
      refreshToken: 'ref-1',
    })
  })

  it('serializes concurrent refresh requests through a single-flight mutex', async () => {
    const storage = new MemoryStorage()
    let resolveRefresh!: (value: Response) => void
    const refreshPromise = new Promise<Response>((resolve) => {
      resolveRefresh = resolve
    })

    const mockFetch = vi.fn().mockImplementation((input: string | URL | Request) => {
      const url = String(input)
      if (url.endsWith('/api/auth/refresh')) {
        return refreshPromise
      }
      return Promise.resolve(new Response('ok', { status: 200 }))
    })

    const client = new AuthClient({ storage, fetchFn: mockFetch })
    client.saveTokens('https://host-a.example', {
      device_id: 'dev_123',
      device_name: 'Phone',
      access_token: 'expired-jwt',
      refresh_token: 'ref-1',
      token_type: 'Bearer',
      expires_in: 900,
    })

    // Fire 3 concurrent refreshes (e.g., 2 REST calls + 1 WS reconnect)
    const p1 = client.refreshSingleFlight('https://host-a.example')
    const p2 = client.refreshSingleFlight('https://host-a.example')
    const p3 = client.refreshSingleFlight('https://host-a.example')

    // Only ONE network POST /api/auth/refresh is issued
    expect(mockFetch).toHaveBeenCalledTimes(1)

    resolveRefresh(
      new Response(
        JSON.stringify({
          device_id: 'dev_123',
          device_name: 'Phone',
          access_token: 'fresh-jwt',
          refresh_token: 'ref-2',
          token_type: 'Bearer',
          expires_in: 900,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )

    const [r1, r2, r3] = await Promise.all([p1, p2, p3])
    expect(r1?.accessToken).toBe('fresh-jwt')
    expect(r2?.accessToken).toBe('fresh-jwt')
    expect(r3?.accessToken).toBe('fresh-jwt')
    expect(client.getTokens('https://host-a.example')?.refreshToken).toBe('ref-2')
  })

  it('retries authorizedFetch once after refresh and invokes onUnrecoverableAuth on 401 refresh failure', async () => {
    const storage = new MemoryStorage()
    const onUnrecoverableAuth = vi.fn()
    const mockFetch = vi.fn().mockImplementation((input: string | URL | Request) => {
      const url = String(input)
      if (url.endsWith('/api/auth/devices')) {
        return Promise.resolve(new Response(JSON.stringify({ detail: 'expired' }), { status: 401 }))
      }
      if (url.endsWith('/api/auth/refresh')) {
        return Promise.resolve(new Response(JSON.stringify({ detail: 'revoked' }), { status: 401 }))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })

    const client = new AuthClient({ storage, fetchFn: mockFetch, onUnrecoverableAuth })
    client.saveTokens('https://host-b.example', {
      device_id: 'dev_999',
      device_name: 'Tablet',
      access_token: 'stale-jwt',
      refresh_token: 'revoked-ref',
      token_type: 'Bearer',
      expires_in: 900,
    })

    const response = await client.authorizedFetch('https://host-b.example', '/api/auth/devices')
    expect(response.status).toBe(401)
    expect(onUnrecoverableAuth).toHaveBeenCalledWith('https://host-b.example')
    expect(client.getTokens('https://host-b.example')).toBeNull()
  })

  it('sends explicit platform when pairing via REST', async () => {
    const storage = new MemoryStorage()
    const mockFetch = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          device_id: 'dev_a1',
          device_name: 'Pixel',
          access_token: 'jwt-a',
          refresh_token: 'ref-a',
          token_type: 'Bearer',
          expires_in: 900,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )

    const client = new AuthClient({ storage, fetchFn: mockFetch, nativeBridge: null })
    await client.pair('https://host-a.example', 'ABCD-EFGH', 'Pixel', 'android')

    const body = JSON.parse(String(mockFetch.mock.calls[0]?.[1]?.body))
    expect(body).toEqual({
      code: 'ABCD-EFGH',
      device_name: 'Pixel',
      platform: 'android',
    })
  })
})

describe('parsePairingQrPayload', () => {
  it('parses purrcy://pair#host=...&code=... QR deep links', () => {
    expect(
      parsePairingQrPayload('purrcy://pair#host=https%3A%2F%2Fnode.example.com&code=AB12-CD34'),
    ).toEqual({
      hostUrl: 'https://node.example.com',
      code: 'AB12-CD34',
    })
  })

  it('parses https://.../pair#host=...&code=... URLs', () => {
    expect(
      parsePairingQrPayload('https://app.purrcy.dev/pair#host=https%3A%2F%2Fmy.tunnel.dev&code=WXYZ-9876'),
    ).toEqual({
      hostUrl: 'https://my.tunnel.dev',
      code: 'WXYZ-9876',
    })
  })

  it('returns nulls for unparseable payloads', () => {
    expect(parsePairingQrPayload('')).toEqual({ hostUrl: null, code: null })
    expect(parsePairingQrPayload('not a pairing link')).toEqual({ hostUrl: null, code: null })
  })
})
