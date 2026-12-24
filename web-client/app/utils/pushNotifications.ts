/**
 * Web Push opt-in, registration, and notification hygiene (ADR-0014).
 *
 * One browser profile holds one push-enabled Host Node: enabling push for a
 * different Host Node first unsubscribes the previous one. The Host Node sends
 * pushes directly to the browser push service, so only the subscribe/ack REST
 * calls cross the tunnel; a dropped ack is retried from a localStorage flag.
 */
import type {
  PushSettingsResponse,
  PushSettingsUpdateRequest,
  PushVapidKeyResponse,
} from '../types/generated/types.gen'

export type AuthorizedFetch = (
  hostUrl: string,
  path: string,
  init?: RequestInit,
) => Promise<Response>

export type PushSupportState =
  | 'unsupported'
  | 'ios-not-installed'
  | 'denied'
  | 'prompt'
  | 'enabled'

export interface PushSupportInput {
  hasServiceWorker: boolean
  hasPushManager: boolean
  hasNotification: boolean
  permission: NotificationPermission | 'unsupported'
  isIos: boolean
  isStandalone: boolean
  hasSubscription: boolean
}

const PENDING_KEY = 'purrcy.push.pending'
const HOST_KEY = 'purrcy.push.host'
const IDB_NAME = 'purrcy-push'
const IDB_STORE = 'hosts'

export interface StoredPushHost {
  hostId: string
  hostUrl: string
}

interface PendingRegistration {
  hostUrl: string
  hostId: string
  endpoint: string
  p256dh: string
  auth: string
  userAgent: string
}

export function detectPushSupport(input: PushSupportInput): PushSupportState {
  if (!input.hasServiceWorker || !input.hasPushManager || !input.hasNotification) {
    return 'unsupported'
  }
  // iOS only exposes Web Push to PWAs installed via Add to Home Screen.
  if (input.isIos && !input.isStandalone) {
    return 'ios-not-installed'
  }
  if (input.permission === 'denied') {
    return 'denied'
  }
  if (input.permission === 'granted' && input.hasSubscription) {
    return 'enabled'
  }
  return 'prompt'
}

export function isIosDevice(userAgent: string): boolean {
  return /iPad|iPhone|iPod/.test(userAgent)
}

export function urlBase64ToUint8Array(base64: string): Uint8Array<ArrayBuffer> {
  const padding = '='.repeat((4 - (base64.length % 4)) % 4)
  const normalized = (base64 + padding).replace(/-/g, '+').replace(/_/g, '/')
  const raw = atob(normalized)
  const output = new Uint8Array(new ArrayBuffer(raw.length))
  for (let i = 0; i < raw.length; i += 1) {
    output[i] = raw.charCodeAt(i)
  }
  return output
}

function readJson<T>(storage: Storage | null, key: string): T | null {
  if (!storage) return null
  const raw = storage.getItem(key)
  if (!raw) return null
  try {
    return JSON.parse(raw) as T
  } catch {
    return null
  }
}

export function getStoredPushHost(storage: Storage | null): StoredPushHost | null {
  return readJson<StoredPushHost>(storage, HOST_KEY)
}

/** Best-effort IndexedDB mapping so the service worker can resolve host deep links and reminder actions. */
export async function savePushHostMapping(
  hostId: string,
  hostUrl: string,
  accessToken?: string | null,
): Promise<void> {
  if (typeof indexedDB === 'undefined') return
  try {
    const db = await new Promise<IDBDatabase>((resolve, reject) => {
      const request = indexedDB.open(IDB_NAME, 1)
      request.onupgradeneeded = () => {
        if (!request.result.objectStoreNames.contains(IDB_STORE)) {
          request.result.createObjectStore(IDB_STORE)
        }
      }
      request.onsuccess = () => resolve(request.result)
      request.onerror = () => reject(request.error)
    })
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(IDB_STORE, 'readwrite')
      const store = tx.objectStore(IDB_STORE)
      const existingReq = store.get(hostId)
      existingReq.onsuccess = () => {
        const prev = (existingReq.result as { hostUrl?: string, accessToken?: string | null } | undefined) ?? {}
        const nextToken = accessToken === undefined ? (prev.accessToken ?? null) : accessToken
        store.put({ hostUrl, accessToken: nextToken }, hostId)
      }
      tx.oncomplete = () => resolve()
      tx.onerror = () => reject(tx.error)
    })
    db.close()
  } catch {
    // Deep links fall back to the active host; never block opt-in on IndexedDB.
  }
}

/** Mirror the active Host Node bearer token into IndexedDB for SW reminder actions. */
export async function syncPushHostAccessToken(
  hostUrl: string,
  accessToken: string | null,
  storage?: Storage | null,
): Promise<void> {
  const store = storage ?? (typeof localStorage !== 'undefined' ? localStorage : null)
  const stored = getStoredPushHost(store)
  if (!stored) return
  const normalizedTarget = hostUrl.replace(/\/+$/, '')
  const normalizedStored = stored.hostUrl.replace(/\/+$/, '')
  if (normalizedTarget !== normalizedStored) return
  await savePushHostMapping(stored.hostId, stored.hostUrl, accessToken)
}

export interface EnablePushOptions {
  hostUrl: string
  authorizedFetch: AuthorizedFetch
  registration: ServiceWorkerRegistration
  storage?: Storage | null
  userAgent?: string
  requestPermission?: () => Promise<NotificationPermission>
}

export type EnablePushResult =
  | { ok: true }
  | { ok: false, error: string, denied?: boolean, pending?: boolean, hostDisabled?: boolean }

export async function enablePush(options: EnablePushOptions): Promise<EnablePushResult> {
  const storage = options.storage ?? (typeof localStorage !== 'undefined' ? localStorage : null)
  const requestPermission =
    options.requestPermission ?? (() => Notification.requestPermission())
  const permission = await requestPermission()
  if (permission !== 'granted') {
    return {
      ok: false,
      denied: permission === 'denied',
      error:
        permission === 'denied'
          ? 'Notifications are blocked for this site. Allow them in your browser settings, then try again.'
          : 'Notifications were not enabled.',
    }
  }

  let keys: PushVapidKeyResponse
  try {
    const response = await options.authorizedFetch(options.hostUrl, '/api/push/vapid-key')
    if (response.status === 404) {
      return { ok: false, hostDisabled: true, error: 'Web Push is disabled on this Host Node.' }
    }
    if (!response.ok) {
      return { ok: false, error: 'Unable to fetch the Host Node push key.' }
    }
    keys = (await response.json()) as PushVapidKeyResponse
  } catch {
    return { ok: false, error: 'Unable to reach the Host Node. Check the tunnel and try again.' }
  }

  let subscription: PushSubscription
  try {
    const existing = await options.registration.pushManager.getSubscription()
    const storedHost = getStoredPushHost(storage)
    if (existing && storedHost && storedHost.hostId !== keys.host_id) {
      // One push-enabled Host Node per browser profile (ADR-0014).
      await existing.unsubscribe()
    }
    subscription
      = (await options.registration.pushManager.getSubscription())
        ?? (await options.registration.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: urlBase64ToUint8Array(keys.public_key),
        }))
  } catch {
    // A rotated VAPID key invalidates the old subscription; retry once fresh.
    try {
      const stale = await options.registration.pushManager.getSubscription()
      if (stale) await stale.unsubscribe()
      subscription = await options.registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: urlBase64ToUint8Array(keys.public_key),
      })
    } catch {
      return { ok: false, error: 'This browser refused the push subscription.' }
    }
  }

  const json = subscription.toJSON()
  const body = {
    endpoint: json.endpoint ?? '',
    p256dh: json.keys?.p256dh ?? '',
    auth: json.keys?.auth ?? '',
    user_agent: options.userAgent ?? (typeof navigator !== 'undefined' ? navigator.userAgent : ''),
  }
  try {
    const response = await options.authorizedFetch(options.hostUrl, '/api/push/subscription', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
    if (!response.ok) {
      return { ok: false, error: 'The Host Node rejected the push subscription.' }
    }
  } catch {
    // Tunnel drop during the ack: keep the subscription and retry on next connect.
    const pending: PendingRegistration = {
      hostUrl: options.hostUrl,
      hostId: keys.host_id,
      endpoint: body.endpoint,
      p256dh: body.p256dh,
      auth: body.auth,
      userAgent: body.user_agent,
    }
    storage?.setItem(PENDING_KEY, JSON.stringify(pending))
    return {
      ok: false,
      pending: true,
      error: 'Subscription created, but the Host Node could not be reached. It will retry automatically.',
    }
  }

  storage?.setItem(HOST_KEY, JSON.stringify({ hostId: keys.host_id, hostUrl: options.hostUrl }))
  storage?.removeItem(PENDING_KEY)
  await savePushHostMapping(keys.host_id, options.hostUrl)
  return { ok: true }
}

/** Retry a subscribe ack dropped by a tunnel outage; idempotent by endpoint. */
export async function retryPendingPushRegistration(options: {
  hostUrl: string
  authorizedFetch: AuthorizedFetch
  storage?: Storage | null
}): Promise<boolean> {
  const storage = options.storage ?? (typeof localStorage !== 'undefined' ? localStorage : null)
  const pending = readJson<PendingRegistration>(storage, PENDING_KEY)
  if (!pending || pending.hostUrl !== options.hostUrl) {
    return false
  }
  try {
    const response = await options.authorizedFetch(options.hostUrl, '/api/push/subscription', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        endpoint: pending.endpoint,
        p256dh: pending.p256dh,
        auth: pending.auth,
        user_agent: pending.userAgent,
      }),
    })
    if (!response.ok) return false
  } catch {
    return false
  }
  storage?.removeItem(PENDING_KEY)
  storage?.setItem(
    HOST_KEY,
    JSON.stringify({ hostId: pending.hostId, hostUrl: pending.hostUrl } satisfies StoredPushHost),
  )
  await savePushHostMapping(pending.hostId, pending.hostUrl)
  return true
}

export async function disablePush(options: {
  hostUrl: string
  authorizedFetch: AuthorizedFetch
  registration: ServiceWorkerRegistration
  storage?: Storage | null
}): Promise<void> {
  const storage = options.storage ?? (typeof localStorage !== 'undefined' ? localStorage : null)
  try {
    const subscription = await options.registration.pushManager.getSubscription()
    if (subscription) await subscription.unsubscribe()
  } catch {
    // Still remove the server-side row below.
  }
  try {
    await options.authorizedFetch(options.hostUrl, '/api/push/subscription', { method: 'DELETE' })
  } catch {
    // Best effort; the Host Node prunes dead subscriptions on 404/410 anyway.
  }
  storage?.removeItem(PENDING_KEY)
  storage?.removeItem(HOST_KEY)
}

export async function sendTestPush(options: {
  hostUrl: string
  authorizedFetch: AuthorizedFetch
}): Promise<{ ok: true } | { ok: false, error: string }> {
  try {
    const response = await options.authorizedFetch(options.hostUrl, '/api/push/test', {
      method: 'POST',
    })
    if (response.status === 404) {
      return { ok: false, error: 'This device has no push subscription yet. Enable notifications first.' }
    }
    if (!response.ok) {
      return { ok: false, error: 'The Host Node could not send the test notification.' }
    }
    return { ok: true }
  } catch {
    return { ok: false, error: 'Unable to reach the Host Node.' }
  }
}

async function readPushError(response: Response, fallback: string): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown }
    if (typeof body.detail === 'string' && body.detail.trim()) {
      return body.detail
    }
  } catch {
    // Ignore non-JSON error bodies.
  }
  return `${fallback} (HTTP ${response.status})`
}

export async function fetchPushSettings(options: {
  hostUrl: string
  authorizedFetch: AuthorizedFetch
}): Promise<PushSettingsResponse> {
  const response = await options.authorizedFetch(options.hostUrl, '/api/push/settings', {
    method: 'GET',
  })
  if (!response.ok) {
    throw new Error(await readPushError(response, 'Unable to load notification settings'))
  }
  return (await response.json()) as PushSettingsResponse
}

export async function updatePushSettings(
  options: {
    hostUrl: string
    authorizedFetch: AuthorizedFetch
  },
  settings: PushSettingsUpdateRequest,
): Promise<PushSettingsResponse> {
  const response = await options.authorizedFetch(options.hostUrl, '/api/push/settings', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(settings),
  })
  if (!response.ok) {
    throw new Error(await readPushError(response, 'Unable to save notification settings'))
  }
  return (await response.json()) as PushSettingsResponse
}

/**
 * Close notifications the open app has already caught up with: Timeline refs at
 * or below latestSeq, and Approval Gate refs no longer pending. Silent pushes
 * are forbidden on iOS, so cleanup happens here instead of in the service worker.
 */
export async function clearStaleNotifications(
  registration: ServiceWorkerRegistration,
  latestSeq: number,
  pendingApprovalIds: ReadonlySet<string>,
): Promise<void> {
  let notifications: Notification[]
  try {
    notifications = await registration.getNotifications()
  } catch {
    return
  }
  for (const notification of notifications) {
    const ref = (notification.data as { ref?: string | null } | null)?.ref
    if (!ref) continue
    if (/^\d+$/.test(ref) && Number(ref) <= latestSeq) {
      notification.close()
    } else if (ref.startsWith('apr_') && !pendingApprovalIds.has(ref)) {
      notification.close()
    }
  }
}
