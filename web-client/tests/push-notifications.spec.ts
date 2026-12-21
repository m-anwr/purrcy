import { describe, expect, it, vi } from 'vitest'
import {
  clearStaleNotifications,
  detectPushSupport,
  disablePush,
  enablePush,
  getStoredPushHost,
  isIosDevice,
  retryPendingPushRegistration,
  sendTestPush,
  urlBase64ToUint8Array,
  type AuthorizedFetch,
  type PushSupportInput,
} from '../app/utils/pushNotifications'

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

function supportInput(overrides: Partial<PushSupportInput> = {}): PushSupportInput {
  return {
    hasServiceWorker: true,
    hasPushManager: true,
    hasNotification: true,
    permission: 'default',
    isIos: false,
    isStandalone: false,
    hasSubscription: false,
    ...overrides,
  }
}

function fakeSubscription(endpoint = 'https://push.example.com/sub') {
  return {
    endpoint,
    toJSON: () => ({
      endpoint,
      keys: { p256dh: 'p256dh-key', auth: 'auth-secret' },
    }),
    unsubscribe: vi.fn(async () => true),
  }
}

function fakeRegistration(options: {
  subscription?: ReturnType<typeof fakeSubscription> | null
  subscribe?: () => Promise<unknown>
  notifications?: Array<{ data: unknown, close: () => void }>
}) {
  let current = options.subscription ?? null
  return {
    pushManager: {
      getSubscription: vi.fn(async () => current),
      subscribe: vi.fn(async (opts: unknown) => {
        if (options.subscribe) return options.subscribe()
        current = fakeSubscription()
        void opts
        return current
      }),
    },
    getNotifications: vi.fn(async () => options.notifications ?? []),
    setCurrent(sub: ReturnType<typeof fakeSubscription> | null) {
      current = sub
    },
  }
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('detectPushSupport', () => {
  it('reports unsupported when any prerequisite API is missing', () => {
    expect(detectPushSupport(supportInput({ hasPushManager: false }))).toBe('unsupported')
    expect(detectPushSupport(supportInput({ hasServiceWorker: false }))).toBe('unsupported')
    expect(detectPushSupport(supportInput({ hasNotification: false }))).toBe('unsupported')
  })

  it('requires Add to Home Screen on iOS before offering opt-in', () => {
    expect(detectPushSupport(supportInput({ isIos: true, isStandalone: false }))).toBe(
      'ios-not-installed',
    )
    expect(detectPushSupport(supportInput({ isIos: true, isStandalone: true }))).toBe('prompt')
  })

  it('distinguishes denied, enabled, and prompt states', () => {
    expect(detectPushSupport(supportInput({ permission: 'denied' }))).toBe('denied')
    expect(
      detectPushSupport(supportInput({ permission: 'granted', hasSubscription: true })),
    ).toBe('enabled')
    expect(
      detectPushSupport(supportInput({ permission: 'granted', hasSubscription: false })),
    ).toBe('prompt')
  })

  it('detects iOS user agents', () => {
    expect(isIosDevice('Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)')).toBe(true)
    expect(isIosDevice('Mozilla/5.0 (Linux; Android 15)')).toBe(false)
  })
})

describe('urlBase64ToUint8Array', () => {
  it('decodes unpadded base64url VAPID keys', () => {
    const bytes = urlBase64ToUint8Array('BAAB')
    expect(Array.from(bytes)).toEqual([4, 0, 1])
  })
})

describe('enablePush', () => {
  const hostUrl = 'https://host.example'
  const keys = { public_key: 'BAAB', host_id: 'host_abc' }

  it('subscribes and registers with the Host Node, storing the push host', async () => {
    const storage = new MemoryStorage()
    const registration = fakeRegistration({})
    const calls: Array<{ path: string, init?: RequestInit }> = []
    const authorizedFetch: AuthorizedFetch = async (_host, path, init) => {
      calls.push({ path, init })
      if (path === '/api/push/vapid-key') return jsonResponse(keys)
      return jsonResponse({ device_id: 'dev_1', registered: true })
    }
    const result = await enablePush({
      hostUrl,
      authorizedFetch,
      registration: registration as unknown as ServiceWorkerRegistration,
      storage,
      requestPermission: async () => 'granted',
      userAgent: 'TestBrowser',
    })
    expect(result).toEqual({ ok: true })
    expect(registration.pushManager.subscribe).toHaveBeenCalledWith({
      userVisibleOnly: true,
      applicationServerKey: expect.any(Uint8Array),
    })
    const put = calls.find((c) => c.path === '/api/push/subscription')
    expect(put?.init?.method).toBe('PUT')
    expect(JSON.parse(String(put?.init?.body))).toMatchObject({
      endpoint: 'https://push.example.com/sub',
      p256dh: 'p256dh-key',
      auth: 'auth-secret',
      user_agent: 'TestBrowser',
    })
    expect(getStoredPushHost(storage)).toEqual({ hostId: 'host_abc', hostUrl })
  })

  it('never subscribes when permission is denied', async () => {
    const registration = fakeRegistration({})
    const authorizedFetch = vi.fn<AuthorizedFetch>()
    const result = await enablePush({
      hostUrl,
      authorizedFetch,
      registration: registration as unknown as ServiceWorkerRegistration,
      storage: new MemoryStorage(),
      requestPermission: async () => 'denied',
    })
    expect(result.ok).toBe(false)
    if (!result.ok) expect(result.denied).toBe(true)
    expect(authorizedFetch).not.toHaveBeenCalled()
    expect(registration.pushManager.subscribe).not.toHaveBeenCalled()
  })

  it('surfaces a Host Node with push disabled', async () => {
    const registration = fakeRegistration({})
    const authorizedFetch: AuthorizedFetch = async () => jsonResponse({}, 404)
    const result = await enablePush({
      hostUrl,
      authorizedFetch,
      registration: registration as unknown as ServiceWorkerRegistration,
      storage: new MemoryStorage(),
      requestPermission: async () => 'granted',
    })
    expect(result.ok).toBe(false)
    if (!result.ok) expect(result.hostDisabled).toBe(true)
  })

  it('unsubscribes the previous Host Node before enabling a new one', async () => {
    const storage = new MemoryStorage()
    storage.setItem(
      'purrcy.push.host',
      JSON.stringify({ hostId: 'host_old', hostUrl: 'https://old.example' }),
    )
    const oldSub = fakeSubscription('https://push.example.com/old')
    const registration = fakeRegistration({ subscription: oldSub })
    const authorizedFetch: AuthorizedFetch = async (_host, path) => {
      if (path === '/api/push/vapid-key') return jsonResponse(keys)
      return jsonResponse({ device_id: 'dev_1', registered: true })
    }
    const result = await enablePush({
      hostUrl,
      authorizedFetch,
      registration: registration as unknown as ServiceWorkerRegistration,
      storage,
      requestPermission: async () => 'granted',
    })
    expect(result).toEqual({ ok: true })
    expect(oldSub.unsubscribe).toHaveBeenCalled()
    expect(getStoredPushHost(storage)?.hostId).toBe('host_abc')
  })

  it('keeps a pending flag when the tunnel drops during the ack', async () => {
    const storage = new MemoryStorage()
    const registration = fakeRegistration({})
    const authorizedFetch: AuthorizedFetch = async (_host, path) => {
      if (path === '/api/push/vapid-key') return jsonResponse(keys)
      throw new Error('tunnel down')
    }
    const result = await enablePush({
      hostUrl,
      authorizedFetch,
      registration: registration as unknown as ServiceWorkerRegistration,
      storage,
      requestPermission: async () => 'granted',
    })
    expect(result.ok).toBe(false)
    if (!result.ok) expect(result.pending).toBe(true)
    expect(storage.getItem('purrcy.push.pending')).toContain('https://push.example.com/sub')
  })
})

describe('retryPendingPushRegistration', () => {
  it('replays the idempotent ack and clears the pending flag', async () => {
    const storage = new MemoryStorage()
    storage.setItem(
      'purrcy.push.pending',
      JSON.stringify({
        hostUrl: 'https://host.example',
        hostId: 'host_abc',
        endpoint: 'https://push.example.com/sub',
        p256dh: 'k',
        auth: 'a',
        userAgent: 'TestBrowser',
      }),
    )
    const authorizedFetch = vi.fn<AuthorizedFetch>(async () =>
      jsonResponse({ device_id: 'dev_1', registered: true }),
    )
    const ok = await retryPendingPushRegistration({
      hostUrl: 'https://host.example',
      authorizedFetch,
      storage,
    })
    expect(ok).toBe(true)
    expect(storage.getItem('purrcy.push.pending')).toBeNull()
    expect(getStoredPushHost(storage)?.hostId).toBe('host_abc')
    const init = authorizedFetch.mock.calls[0]?.[2]
    expect(init?.method).toBe('PUT')
  })

  it('ignores pending registrations for a different host', async () => {
    const storage = new MemoryStorage()
    storage.setItem(
      'purrcy.push.pending',
      JSON.stringify({ hostUrl: 'https://other.example', hostId: 'h', endpoint: 'e', p256dh: 'k', auth: 'a', userAgent: '' }),
    )
    const authorizedFetch = vi.fn<AuthorizedFetch>()
    const ok = await retryPendingPushRegistration({
      hostUrl: 'https://host.example',
      authorizedFetch,
      storage,
    })
    expect(ok).toBe(false)
    expect(authorizedFetch).not.toHaveBeenCalled()
  })
})

describe('disablePush and sendTestPush', () => {
  it('unsubscribes locally and removes the server row', async () => {
    const storage = new MemoryStorage()
    storage.setItem('purrcy.push.host', JSON.stringify({ hostId: 'h', hostUrl: 'u' }))
    const sub = fakeSubscription()
    const registration = fakeRegistration({ subscription: sub })
    const authorizedFetch = vi.fn<AuthorizedFetch>(async () =>
      jsonResponse({ device_id: 'dev_1', registered: true }),
    )
    await disablePush({
      hostUrl: 'https://host.example',
      authorizedFetch,
      registration: registration as unknown as ServiceWorkerRegistration,
      storage,
    })
    expect(sub.unsubscribe).toHaveBeenCalled()
    expect(authorizedFetch.mock.calls[0]?.[1]).toBe('/api/push/subscription')
    expect(authorizedFetch.mock.calls[0]?.[2]?.method).toBe('DELETE')
    expect(getStoredPushHost(storage)).toBeNull()
  })

  it('reports a missing subscription on test push', async () => {
    const authorizedFetch: AuthorizedFetch = async () => jsonResponse({}, 404)
    const result = await sendTestPush({ hostUrl: 'https://host.example', authorizedFetch })
    expect(result.ok).toBe(false)
  })
})

describe('clearStaleNotifications', () => {
  it('closes caught-up Timeline and resolved Approval notifications only', async () => {
    const closed: string[] = []
    const make = (ref: string | null) => ({
      data: { ref },
      close: () => closed.push(ref ?? 'none'),
    })
    const registration = fakeRegistration({
      notifications: [
        make('3'), // caught up
        make('9'), // still ahead of local seq
        make('apr_gone'), // resolved
        make('apr_pending'), // still pending
        make('bg_task'), // task refs are left to the tray
        make(null),
      ],
    })
    await clearStaleNotifications(
      registration as unknown as ServiceWorkerRegistration,
      5,
      new Set(['apr_pending']),
    )
    expect(closed).toEqual(['3', 'apr_gone'])
  })
})
