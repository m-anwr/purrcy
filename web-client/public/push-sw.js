/* Purrcy Web Push handlers (ADR-0014), imported by the Workbox service worker.
 * Every push shows a visible notification (iOS forbids silent pushes); the page
 * closes stale ones once it catches up. Deep links carry no tokens. */

self.addEventListener('push', (event) => {
  let payload = null
  try {
    payload = event.data ? event.data.json() : null
  } catch {
    payload = null
  }
  const title = (payload && payload.title) || 'Purrcy'
  const body = (payload && payload.body) || 'Purrcy has something for you.'
  const options = {
    body,
    tag: (payload && payload.tag) || 'purrcy',
    renotify: Boolean(payload && payload.urgency === 'urgent'),
    requireInteraction: Boolean(payload && payload.source === 'approval'),
    icon: '/icons/app-icon-192.png',
    badge: '/icons/app-icon-64.png',
    data: {
      ref: (payload && payload.ref) || null,
      host_id: (payload && payload.host_id) || null,
      source: (payload && payload.source) || null,
    },
  }
  event.waitUntil(self.registration.showNotification(title, options))
})

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const data = event.notification.data || {}
  const params = new URLSearchParams()
  if (data.ref) params.set('ref', String(data.ref))
  if (data.host_id) params.set('host_id', String(data.host_id))
  const query = params.toString()
  const url = query ? `/?${query}` : '/'
  event.waitUntil(
    (async () => {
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
    })(),
  )
})
