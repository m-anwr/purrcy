/* Purrcy Web Push handlers (ADR-0014 & ADR-0017), imported by the Workbox service worker.
 * Every push shows a visible notification (iOS forbids silent pushes); the page
 * closes stale ones once it catches up. Deep links carry no tokens. */

const PUSH_IDB_NAME = 'purrcy-push'
const PUSH_IDB_STORE = 'hosts'

function readPushHostRecord(hostId) {
  if (!hostId || typeof indexedDB === 'undefined') {
    return Promise.resolve(null)
  }
  return new Promise((resolve) => {
    try {
      const req = indexedDB.open(PUSH_IDB_NAME, 1)
      req.onupgradeneeded = () => {
        if (!req.result.objectStoreNames.contains(PUSH_IDB_STORE)) {
          req.result.createObjectStore(PUSH_IDB_STORE)
        }
      }
      req.onsuccess = () => {
        try {
          const db = req.result
          const tx = db.transaction(PUSH_IDB_STORE, 'readonly')
          const getReq = tx.objectStore(PUSH_IDB_STORE).get(hostId)
          getReq.onsuccess = () => {
            db.close()
            resolve(getReq.result || null)
          }
          getReq.onerror = () => {
            db.close()
            resolve(null)
          }
        } catch {
          resolve(null)
        }
      }
      req.onerror = () => resolve(null)
    } catch {
      resolve(null)
    }
  })
}

async function openOrFocusApp(url, data) {
  const clientList = await self.clients.matchAll({
    type: 'window',
    includeUncontrolled: true,
  })
  for (const client of clientList) {
    if ('focus' in client) {
      await client.focus()
      client.postMessage({
        type: 'purrcy:notification-click',
        ref: data.ref || null,
        hostId: data.host_id || null,
      })
      return
    }
  }
  await self.clients.openWindow(url)
}

self.addEventListener('push', (event) => {
  let payload = null
  try {
    payload = event.data ? event.data.json() : null
  } catch {
    payload = null
  }
  const source = (payload && payload.source) || null
  const ref = (payload && payload.ref) || null
  const title = (payload && payload.title) || 'Purrcy'
  const body = (payload && payload.body) || 'Purrcy has something for you.'
  const options = {
    body,
    tag: (payload && payload.tag) || 'purrcy',
    renotify: Boolean(payload && payload.urgency === 'urgent'),
    requireInteraction: Boolean(source === 'approval' || source === 'reminder'),
    icon: '/icons/app-icon-192.png',
    badge: '/icons/app-icon-64.png',
    data: {
      ref,
      host_id: (payload && payload.host_id) || null,
      source,
    },
  }
  if (source === 'reminder' && ref) {
    options.actions = [
      { action: 'done', title: 'Done' },
      { action: 'snooze', title: 'Snooze 15m' },
    ]
  }
  event.waitUntil(self.registration.showNotification(title, options))
})

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const data = event.notification.data || {}
  const action = event.action || ''
  const params = new URLSearchParams()
  if (data.ref) params.set('ref', String(data.ref))
  if (data.host_id) params.set('host_id', String(data.host_id))
  const query = params.toString()
  const url = query ? `/?${query}` : '/'

  if (data.source === 'reminder' && data.ref && (action === 'done' || action === 'snooze')) {
    event.waitUntil(
      (async () => {
        const record = await readPushHostRecord(data.host_id)
        const hostUrl = record && typeof record.hostUrl === 'string' ? record.hostUrl.replace(/\/+$/, '') : ''
        const accessToken = record && typeof record.accessToken === 'string' ? record.accessToken : ''
        if (hostUrl && accessToken) {
          const endpoint =
            action === 'done'
              ? `${hostUrl}/api/reminders/${encodeURIComponent(String(data.ref))}/complete`
              : `${hostUrl}/api/reminders/${encodeURIComponent(String(data.ref))}/snooze`
          const payload = action === 'done' ? { status: 'done' } : { minutes: 15 }
          try {
            const resp = await fetch(endpoint, {
              method: 'POST',
              headers: {
                'Content-Type': 'application/json',
                Authorization: `Bearer ${accessToken}`,
              },
              body: JSON.stringify(payload),
            })
            if (resp.ok) {
              return
            }
          } catch {
            // Fall through to opening the app so the user can act directly.
          }
        }
        await openOrFocusApp(url, data)
      })(),
    )
    return
  }

  event.waitUntil(openOrFocusApp(url, data))
})
