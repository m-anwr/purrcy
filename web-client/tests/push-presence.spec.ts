import { describe, expect, it } from 'vitest'
import type { ClientEvent, ServerEvent } from '../app/types/generated/types.gen'
import { RealtimeSession, type WebSocketLike } from '../app/utils/realtimeSession'

class FakeWebSocket implements WebSocketLike {
  readyState = 0
  sent: ClientEvent[] = []
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null

  open(): void {
    this.readyState = 1
    this.onopen?.(new Event('open'))
  }

  send(data: string): void {
    this.sent.push(JSON.parse(data) as ClientEvent)
  }

  receive(event: ServerEvent): void {
    this.onmessage?.({ data: JSON.stringify(event) } as MessageEvent)
  }

  close(): void {
    this.readyState = 3
  }
}

const SNAPSHOT: ServerEvent = {
  type: 'session.snapshot',
  latest_seq: 0,
  pending_approvals: [],
  active_background_tasks: [],
}

function makeSession(socket: FakeWebSocket): RealtimeSession {
  return new RealtimeSession({
    getHostUrl: () => 'https://host.example',
    getAccessToken: () => 'tok-1',
    refreshAccessToken: async () => true,
    authorizedFetch: async () => new Response('{}', { status: 200 }),
    createWebSocket: () => socket,
  })
}

describe('client.presence', () => {
  it('announces presence right after session.snapshot', () => {
    const socket = new FakeWebSocket()
    const session = makeSession(socket)
    session.connect()
    socket.open()
    socket.receive(SNAPSHOT)
    const presence = socket.sent.filter((e) => e.type === 'client.presence')
    expect(presence).toHaveLength(1)
    expect(presence[0]).toMatchObject({ type: 'client.presence', state: 'visible' })
    session.dispose()
  })

  it('reports hidden/visible transitions while connected', () => {
    const socket = new FakeWebSocket()
    const session = makeSession(socket)
    session.connect()
    socket.open()
    socket.receive(SNAPSHOT)
    session.handleVisibilityChange(false)
    session.handleVisibilityChange(true)
    const presence = socket.sent.filter((e) => e.type === 'client.presence')
    expect(presence.map((e) => (e.type === 'client.presence' ? e.state : null))).toEqual([
      'visible',
      'hidden',
      'visible',
    ])
    session.dispose()
  })

  it('does not send presence while disconnected', () => {
    const socket = new FakeWebSocket()
    const session = makeSession(socket)
    session.handleVisibilityChange(false)
    expect(socket.sent.filter((e) => e.type === 'client.presence')).toHaveLength(0)
    session.dispose()
  })
})
