import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import FloatingStatusStage from '../app/components/FloatingStatusStage.vue'
import type { ClientEvent, ServerEvent, TimelineResponse } from '../app/types/generated/types.gen'
import type { StageLayout } from '../app/utils/stageLayout'
import {
  clearComposerDraft,
  loadComposerDraft,
  saveComposerDraft,
} from '../app/utils/composerDraft'
import {
  computeReconnectDelayMs,
  PING_INTERVAL_MS,
  RealtimeSession,
  WATCHDOG_HARD_MS,
  WATCHDOG_SOFT_MS,
  type WebSocketLike,
} from '../app/utils/realtimeSession'
import {
  TimelineController,
  WATCHDOG_SLOW_LABEL,
} from '../app/utils/timeline'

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

afterEach(() => {
  vi.useRealTimers()
})

describe('composerDraft persistence', () => {
  it('persists, loads, and clears unsent composer drafts in localStorage', () => {
    const storage = new MemoryStorage()
    expect(loadComposerDraft(storage)).toBe('')

    saveComposerDraft('Remember to check disk space', storage)
    expect(loadComposerDraft(storage)).toBe('Remember to check disk space')

    saveComposerDraft('', storage)
    expect(loadComposerDraft(storage)).toBe('')

    saveComposerDraft('Offline note', storage)
    clearComposerDraft(storage)
    expect(loadComposerDraft(storage)).toBe('')
  })
})

describe('TimelineController watchdog and retry transitions', () => {
  it('updates stage label on 15s slow notice and restores previous label on liveness recovery', () => {
    const controller = new TimelineController()
    controller.applyServerEvent({
      type: 'status.update',
      turn_id: 'turn_1',
      mascot_state: 'thinking',
      stage_text: 'Searching context...',
      started_at: '2026-12-14T00:00:00Z',
    })

    controller.markWatchdogSlow()
    expect(controller.getState().watchdogSlow).toBe(true)
    expect(controller.getState().stageText).toBe(WATCHDOG_SLOW_LABEL)
    expect(controller.getState().stageText).toBe('Purrcy is taking longer than usual...')
    expect(controller.getState().stageVisible).toBe(true)

    controller.clearWatchdogSlow()
    expect(controller.getState().watchdogSlow).toBe(false)
    expect(controller.getState().stageText).toBe('Searching context...')
    controller.dispose()
  })

  it('transitions to Embarrassed with retryAvailable on 35s timeout and tracks client_msg_id', () => {
    const controller = new TimelineController()
    controller.applyServerEvent({
      type: 'status.update',
      turn_id: 'turn_1',
      mascot_state: 'thinking',
      stage_text: 'Thinking...',
      started_at: '2026-12-14T00:00:00Z',
    })

    controller.markWatchdogTimedOut()
    const timedOut = controller.getState()
    expect(timedOut.mascotState).toBe('embarrassed')
    expect(timedOut.stageVisible).toBe(true)
    expect(timedOut.retryAvailable).toBe(true)
    expect(timedOut.watchdogSlow).toBe(false)
    expect(timedOut.activeTurnId).toBeNull()

    expect(controller.hasMessageWithClientMsgId('cmsg-1')).toBe(false)
    controller.mergeHistory([
      {
        seq: 1,
        message_id: 'm1',
        role: 'user',
        content: 'Hello',
        client_msg_id: 'cmsg-1',
        created_at: '2026-12-14T00:00:01Z',
      },
    ])
    expect(controller.hasMessageWithClientMsgId('cmsg-1')).toBe(true)

    controller.clearRetryState()
    expect(controller.getState().retryAvailable).toBe(false)
    controller.dispose()
  })
})

class FakeWebSocket implements WebSocketLike {
  static readonly CONNECTING = 0
  static readonly OPEN = 1
  static readonly CLOSING = 2
  static readonly CLOSED = 3

  readyState = FakeWebSocket.CONNECTING
  sent: ClientEvent[] = []
  closed = false
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null

  constructor(public readonly url: string) {}

  open(): void {
    this.readyState = FakeWebSocket.OPEN
    this.onopen?.(new Event('open'))
  }

  send(data: string): void {
    this.sent.push(JSON.parse(data) as ClientEvent)
  }

  receive(event: ServerEvent): void {
    this.onmessage?.({ data: JSON.stringify(event) } as MessageEvent)
  }

  close(code = 1000, reason = ''): void {
    this.closed = true
    this.readyState = FakeWebSocket.CLOSED
    this.onclose?.({ code, reason } as CloseEvent)
  }

  drop(code = 1006): void {
    this.readyState = FakeWebSocket.CLOSED
    this.onclose?.({ code, reason: 'network drop' } as CloseEvent)
  }
}

async function flushMicrotasks(): Promise<void> {
  for (let i = 0; i < 10; i++) {
    await Promise.resolve()
  }
}

function makeTimelineResponse(body: TimelineResponse): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('RealtimeSession watchdog, keepalives, backoff, and smart retry', () => {
  it('sends ping every 5s and resets the active Turn watchdog on pong/status/token frames', () => {
    vi.useFakeTimers()
    const sockets: FakeWebSocket[] = []
    const session = new RealtimeSession({
      getHostUrl: () => 'https://host.example',
      getAccessToken: () => 'tok-1',
      refreshAccessToken: async () => false,
      authorizedFetch: async () =>
        makeTimelineResponse({ messages: [], latest_seq: 0, has_more: false }),
      createWebSocket: (url) => {
        const ws = new FakeWebSocket(url)
        sockets.push(ws)
        return ws
      },
      generateId: () => 'cmsg-keepalive',
    })

    session.connect()
    const ws = sockets[0]!
    ws.open()
    ws.receive({ type: 'session.snapshot', latest_seq: 0 })

    expect(session.sendPrompt('Hello Purrcy')).toBe(true)
    ws.receive({
      type: 'status.update',
      turn_id: 'turn_1',
      mascot_state: 'thinking',
      stage_text: 'Thinking...',
      started_at: '2026-12-14T00:00:00Z',
    })

    // Advance 5s -> ping sent; server replies pong -> resets watchdog
    vi.advanceTimersByTime(PING_INTERVAL_MS)
    const pings1 = ws.sent.filter((e) => e.type === 'ping')
    expect(pings1).toHaveLength(1)
    ws.receive({ type: 'pong', ts: pings1[0]!.ts })

    // Advance another 10s (total 15s since start, but only 10s since last pong) -> NOT slow yet
    vi.advanceTimersByTime(10_000)
    expect(session.getState().timeline.watchdogSlow).toBe(false)
    expect(session.getState().timeline.stageText).toBe('Thinking...')

    // Advance another 5s (15s since last pong) -> soft watchdog fires
    vi.advanceTimersByTime(5_000)
    expect(session.getState().timeline.watchdogSlow).toBe(true)
    expect(session.getState().timeline.stageText).toBe(WATCHDOG_SLOW_LABEL)

    // Receiving pong recovers from slow label and resets the 35s timer
    ws.receive({ type: 'pong', ts: Date.now() })
    expect(session.getState().timeline.watchdogSlow).toBe(false)
    expect(session.getState().timeline.stageText).toBe('Thinking...')

    session.dispose()
  })

  it('triggers soft notice at exactly 15,000ms and hard disconnect + Embarrassed + draft restore at exactly 35,000ms', () => {
    vi.useFakeTimers()
    const sockets: FakeWebSocket[] = []
    const restoredDrafts: string[] = []

    const session = new RealtimeSession({
      getHostUrl: () => 'https://host.example',
      getAccessToken: () => 'tok-1',
      refreshAccessToken: async () => false,
      authorizedFetch: async () =>
        makeTimelineResponse({ messages: [], latest_seq: 0, has_more: false }),
      createWebSocket: (url) => {
        const ws = new FakeWebSocket(url)
        sockets.push(ws)
        return ws
      },
      onRestoreComposerDraft: (text) => restoredDrafts.push(text),
      generateId: () => 'cmsg-stall',
    })

    session.connect()
    const ws = sockets[0]!
    ws.open()
    ws.receive({ type: 'session.snapshot', latest_seq: 0 })

    expect(session.sendPrompt('Analyze my logs')).toBe(true)
    ws.receive({
      type: 'status.update',
      turn_id: 'turn_stall',
      mascot_state: 'thinking',
      stage_text: 'Thinking...',
      started_at: '2026-12-14T00:00:00Z',
    })

    // 14,999ms -> still normal
    vi.advanceTimersByTime(WATCHDOG_SOFT_MS - 1)
    expect(session.getState().timeline.watchdogSlow).toBe(false)
    expect(session.getState().timeline.stageText).toBe('Thinking...')

    // 15,000ms -> exact soft notice
    vi.advanceTimersByTime(1)
    expect(session.getState().timeline.watchdogSlow).toBe(true)
    expect(session.getState().timeline.stageText).toBe('Purrcy is taking longer than usual...')
    expect(ws.closed).toBe(false)

    // 34,999ms -> still waiting, socket not forcibly closed
    vi.advanceTimersByTime(WATCHDOG_HARD_MS - WATCHDOG_SOFT_MS - 1)
    expect(ws.closed).toBe(false)
    expect(session.getState().timeline.retryAvailable).toBe(false)

    // 35,000ms -> forcibly closes socket, Embarrassed state, restores prompt, shows retry
    vi.advanceTimersByTime(1)
    expect(ws.closed).toBe(true)
    const snap = session.getState()
    expect(snap.connectionStatus).toBe('disconnected')
    expect(snap.timeline.mascotState).toBe('embarrassed')
    expect(snap.timeline.stageVisible).toBe(true)
    expect(snap.timeline.retryAvailable).toBe(true)
    expect(restoredDrafts).toEqual(['Analyze my logs'])

    // Does not auto-reconnect while waiting for user's Retry click
    vi.advanceTimersByTime(20_000)
    expect(sockets).toHaveLength(1)

    session.dispose()
  })

  it('pauses the 15s/35s watchdog during an Approval Gate (alert) while keeping pings active', () => {
    vi.useFakeTimers()
    const sockets: FakeWebSocket[] = []

    const session = new RealtimeSession({
      getHostUrl: () => 'https://host.example',
      getAccessToken: () => 'tok-1',
      refreshAccessToken: async () => false,
      authorizedFetch: async () =>
        makeTimelineResponse({ messages: [], latest_seq: 0, has_more: false }),
      createWebSocket: (url) => {
        const ws = new FakeWebSocket(url)
        sockets.push(ws)
        return ws
      },
    })

    session.connect()
    const ws = sockets[0]!
    ws.open()
    ws.receive({ type: 'session.snapshot', latest_seq: 0 })
    ws.receive({
      type: 'status.update',
      turn_id: 'turn_gate',
      mascot_state: 'thinking',
      stage_text: 'Thinking...',
      started_at: '2026-12-14T00:00:00Z',
    })
    ws.receive({
      type: 'approval.request',
      approval_id: 'appr_1',
      turn_id: 'turn_gate',
      action_summary: 'Write config',
      detail: 'echo hi > test.txt',
    })

    // Advance 60 seconds with zero server frames: watchdog must stay paused, pings must keep firing
    vi.advanceTimersByTime(60_000)
    expect(ws.closed).toBe(false)
    expect(session.getState().timeline.mascotState).toBe('alert')
    expect(session.getState().timeline.watchdogSlow).toBe(false)
    expect(session.getState().timeline.retryAvailable).toBe(false)
    expect(ws.sent.filter((e) => e.type === 'ping').length).toBeGreaterThanOrEqual(10)

    // Resolving approval resumes the watchdog
    ws.receive({ type: 'approval.resolved', approval_id: 'appr_1', decision: 'approve' })
    vi.advanceTimersByTime(WATCHDOG_SOFT_MS)
    expect(session.getState().timeline.watchdogSlow).toBe(true)

    session.dispose()
  })

  it('smart retry reconciles after_seq first and skips re-sending prompt when Turn already completed', async () => {
    vi.useFakeTimers()
    const sockets: FakeWebSocket[] = []
    const clearedDrafts: string[] = []
    const fetchCalls: string[] = []

    const session = new RealtimeSession({
      getHostUrl: () => 'https://host.example',
      getAccessToken: () => 'tok-1',
      refreshAccessToken: async () => false,
      authorizedFetch: async (_host, path) => {
        fetchCalls.push(path)
        return makeTimelineResponse({
          messages: [
            {
              seq: 1,
              message_id: 'm1',
              role: 'user',
              content: 'Hello smart retry',
              client_msg_id: 'cmsg-done',
              created_at: '2026-12-14T00:00:01Z',
            },
            {
              seq: 2,
              message_id: 'm2',
              role: 'assistant',
              content: 'Already finished!',
              client_msg_id: null,
              created_at: '2026-12-14T00:00:05Z',
            },
          ],
          latest_seq: 2,
          has_more: false,
        })
      },
      createWebSocket: (url) => {
        const ws = new FakeWebSocket(url)
        sockets.push(ws)
        return ws
      },
      onClearRestoredDraft: (text) => clearedDrafts.push(text),
      generateId: () => 'cmsg-done',
    })

    session.connect()
    const ws1 = sockets[0]!
    ws1.open()
    ws1.receive({ type: 'session.snapshot', latest_seq: 0 })
    session.sendPrompt('Hello smart retry')

    // Stall for 35s
    vi.advanceTimersByTime(WATCHDOG_HARD_MS)
    expect(session.getState().timeline.retryAvailable).toBe(true)

    // Click Retry -> reconnects, fetches history, finds cmsg-done already completed
    session.retryStalledTurn()
    const ws2 = sockets[1]!
    ws2.open()
    ws2.receive({ type: 'session.snapshot', latest_seq: 2, turn_id: null })
    await flushMicrotasks()

    expect(fetchCalls.length).toBe(1)
    expect(ws2.sent.filter((e) => e.type === 'prompt.send')).toHaveLength(0)
    expect(session.getState().timeline.messages.map((m) => m.seq)).toEqual([1, 2])
    expect(session.getState().timeline.retryAvailable).toBe(false)
    expect(clearedDrafts).toEqual(['Hello smart retry'])

    session.dispose()
  })

  it('smart retry skips re-sending prompt when Turn is still in-flight on Host Node', async () => {
    vi.useFakeTimers()
    const sockets: FakeWebSocket[] = []

    const session = new RealtimeSession({
      getHostUrl: () => 'https://host.example',
      getAccessToken: () => 'tok-1',
      refreshAccessToken: async () => false,
      authorizedFetch: async () =>
        makeTimelineResponse({
          messages: [
            {
              seq: 1,
              message_id: 'm1',
              role: 'user',
              content: 'Still running',
              client_msg_id: 'cmsg-inflight',
              created_at: '2026-12-14T00:00:01Z',
            },
          ],
          latest_seq: 1,
          has_more: false,
        }),
      createWebSocket: (url) => {
        const ws = new FakeWebSocket(url)
        sockets.push(ws)
        return ws
      },
      generateId: () => 'cmsg-inflight',
    })

    session.connect()
    sockets[0]!.open()
    sockets[0]!.receive({ type: 'session.snapshot', latest_seq: 0 })
    session.sendPrompt('Still running')

    vi.advanceTimersByTime(WATCHDOG_HARD_MS)
    session.retryStalledTurn()

    const ws2 = sockets[1]!
    ws2.open()
    ws2.receive({
      type: 'session.snapshot',
      latest_seq: 1,
      turn_id: 'turn_live',
      mascot_state: 'thinking',
      stage_text: 'Still working...',
      buffered_text: 'Partial ',
    })
    await flushMicrotasks()

    expect(ws2.sent.filter((e) => e.type === 'prompt.send')).toHaveLength(0)
    expect(session.getState().timeline.activeTurnId).toBe('turn_live')
    expect(session.getState().timeline.streamingText).toBe('Partial ')
    expect(session.getState().timeline.retryAvailable).toBe(false)

    session.dispose()
  })

  it('smart retry re-sends prompt.send with the exact same client_msg_id when Host Node never received it', async () => {
    vi.useFakeTimers()
    const sockets: FakeWebSocket[] = []

    const session = new RealtimeSession({
      getHostUrl: () => 'https://host.example',
      getAccessToken: () => 'tok-1',
      refreshAccessToken: async () => false,
      authorizedFetch: async () =>
        makeTimelineResponse({ messages: [], latest_seq: 0, has_more: false }),
      createWebSocket: (url) => {
        const ws = new FakeWebSocket(url)
        sockets.push(ws)
        return ws
      },
      generateId: () => 'cmsg-lost-in-transit',
    })

    session.connect()
    sockets[0]!.open()
    sockets[0]!.receive({ type: 'session.snapshot', latest_seq: 0 })
    session.sendPrompt('Dropped before reaching host')

    vi.advanceTimersByTime(WATCHDOG_HARD_MS)
    session.retryStalledTurn()

    const ws2 = sockets[1]!
    ws2.open()
    ws2.receive({ type: 'session.snapshot', latest_seq: 0, turn_id: null })
    await flushMicrotasks()

    const resent = ws2.sent.filter((e) => e.type === 'prompt.send')
    expect(resent).toEqual([
      {
        type: 'prompt.send',
        client_msg_id: 'cmsg-lost-in-transit',
        text: 'Dropped before reaching host',
      },
    ])
    expect(session.getState().timeline.retryAvailable).toBe(false)

    session.dispose()
  })

  it('backs off exponentially with jitter (1s -> 2s -> 4s -> 8s -> 15s cap) and retries immediately on online or tab visibility', () => {
    vi.useFakeTimers()

    // Verify backoff schedule at midpoint random=0.5
    expect(computeReconnectDelayMs(0, () => 0.5)).toBe(1000)
    expect(computeReconnectDelayMs(1, () => 0.5)).toBe(2000)
    expect(computeReconnectDelayMs(2, () => 0.5)).toBe(4000)
    expect(computeReconnectDelayMs(3, () => 0.5)).toBe(8000)
    expect(computeReconnectDelayMs(4, () => 0.5)).toBe(15000)
    expect(computeReconnectDelayMs(10, () => 0.99)).toBeLessThanOrEqual(15000)

    const sockets: FakeWebSocket[] = []
    const session = new RealtimeSession({
      getHostUrl: () => 'https://host.example',
      getAccessToken: () => 'tok-1',
      refreshAccessToken: async () => false,
      authorizedFetch: async () =>
        makeTimelineResponse({ messages: [], latest_seq: 0, has_more: false }),
      createWebSocket: (url) => {
        const ws = new FakeWebSocket(url)
        sockets.push(ws)
        return ws
      },
      random: () => 0.5,
    })

    session.connect()
    expect(sockets).toHaveLength(1)

    // Drop 1 -> schedules 1000ms backoff
    sockets[0]!.drop()
    expect(session.getState().connectionStatus).toBe('reconnecting')
    vi.advanceTimersByTime(999)
    expect(sockets).toHaveLength(1)
    vi.advanceTimersByTime(1)
    expect(sockets).toHaveLength(2)

    // Drop 2 -> schedules 2000ms backoff, interrupted immediately by browser online event
    sockets[1]!.drop()
    vi.advanceTimersByTime(500)
    expect(sockets).toHaveLength(2)
    session.handleOnline()
    expect(sockets).toHaveLength(3)

    // Drop 3 -> interrupted immediately by tab becoming visible
    sockets[2]!.drop()
    session.handleVisibilityChange(true)
    expect(sockets).toHaveLength(4)

    session.dispose()
  })

  it('clears Embarrassed retry state when retrying a stalled Turn hydrated from another device (no pendingPrompt)', async () => {
    vi.useFakeTimers()
    const sockets: FakeWebSocket[] = []

    const session = new RealtimeSession({
      getHostUrl: () => 'https://host.example',
      getAccessToken: () => 'tok-1',
      refreshAccessToken: async () => false,
      authorizedFetch: async () =>
        makeTimelineResponse({
          messages: [
            {
              seq: 1,
              message_id: 'm1',
              role: 'user',
              content: 'From phone',
              client_msg_id: 'phone-1',
              created_at: '2026-12-14T00:00:01Z',
            },
            {
              seq: 2,
              message_id: 'm2',
              role: 'assistant',
              content: 'Completed on host',
              client_msg_id: null,
              created_at: '2026-12-14T00:00:05Z',
            },
          ],
          latest_seq: 2,
          has_more: false,
        }),
      createWebSocket: (url) => {
        const ws = new FakeWebSocket(url)
        sockets.push(ws)
        return ws
      },
    })

    session.connect()
    sockets[0]!.open()
    // Hydrate an active Turn started on another Paired Device (pendingPrompt is null)
    sockets[0]!.receive({
      type: 'session.snapshot',
      latest_seq: 1,
      turn_id: 'turn_remote',
      mascot_state: 'thinking',
      stage_text: 'Thinking...',
    })
    await flushMicrotasks()

    vi.advanceTimersByTime(WATCHDOG_HARD_MS)
    expect(session.getState().timeline.mascotState).toBe('embarrassed')
    expect(session.getState().timeline.retryAvailable).toBe(true)

    session.retryStalledTurn()
    sockets[1]!.open()
    sockets[1]!.receive({ type: 'session.snapshot', latest_seq: 2, turn_id: null })
    await flushMicrotasks()

    expect(session.getState().timeline.retryAvailable).toBe(false)
    expect(session.getState().timeline.stageVisible).toBe(false)
    expect(session.getState().timeline.messages.map((m) => m.seq)).toEqual([1, 2])

    session.dispose()
  })

  it('reconciles and re-sends pendingPrompt if socket drops and auto-reconnects before 35s', async () => {
    vi.useFakeTimers()
    const sockets: FakeWebSocket[] = []

    const session = new RealtimeSession({
      getHostUrl: () => 'https://host.example',
      getAccessToken: () => 'tok-1',
      refreshAccessToken: async () => false,
      authorizedFetch: async () =>
        makeTimelineResponse({ messages: [], latest_seq: 0, has_more: false }),
      createWebSocket: (url) => {
        const ws = new FakeWebSocket(url)
        sockets.push(ws)
        return ws
      },
      random: () => 0.5,
      generateId: () => 'cmsg-drop-fast',
    })

    session.connect()
    sockets[0]!.open()
    sockets[0]!.receive({ type: 'session.snapshot', latest_seq: 0 })
    session.sendPrompt('Fast drop prompt')

    // Socket drops immediately before Host Node receives prompt.send
    sockets[0]!.drop()
    vi.advanceTimersByTime(1000)
    expect(sockets).toHaveLength(2)

    // Reconnects cleanly; Host Node reports latest_seq=0, turn_id=null -> re-sends prompt with same client_msg_id
    sockets[1]!.open()
    sockets[1]!.receive({ type: 'session.snapshot', latest_seq: 0, turn_id: null })
    await flushMicrotasks()

    const resent = sockets[1]!.sent.filter((e) => e.type === 'prompt.send')
    expect(resent).toEqual([
      {
        type: 'prompt.send',
        client_msg_id: 'cmsg-drop-fast',
        text: 'Fast drop prompt',
      },
    ])

    session.dispose()
  })

  it('allows sendPrompt with empty/whitespace text when attachmentIds are provided and rejects empty without attachments', () => {
    const sockets: FakeWebSocket[] = []
    const session = new RealtimeSession({
      getHostUrl: () => 'https://host.example',
      getAccessToken: () => 'tok-1',
      refreshAccessToken: async () => false,
      authorizedFetch: async () =>
        makeTimelineResponse({ messages: [], latest_seq: 0, has_more: false }),
      createWebSocket: (url) => {
        const ws = new FakeWebSocket(url)
        sockets.push(ws)
        return ws
      },
      generateId: () => 'cmsg-img-only',
    })

    session.connect()
    const ws = sockets[0]!
    ws.open()
    ws.receive({ type: 'session.snapshot', latest_seq: 0 })

    expect(session.sendPrompt('   ', [])).toBe(false)
    expect(ws.sent.filter((e) => e.type === 'prompt.send')).toHaveLength(0)

    expect(session.sendPrompt('   ', ['att_1'])).toBe(true)
    expect(ws.sent.filter((e) => e.type === 'prompt.send')).toEqual([
      {
        type: 'prompt.send',
        client_msg_id: 'cmsg-img-only',
        text: '',
        attachment_ids: ['att_1'],
      },
    ])

    session.dispose()
  })

  it('schedules reconnect on 4401 when token refresh fails transiently while still paired', async () => {
    vi.useFakeTimers()
    const sockets: FakeWebSocket[] = []
    let token: string | null = 'expired-jwt'
    const refreshAccessToken = vi.fn(async () => false)

    const session = new RealtimeSession({
      getHostUrl: () => 'https://host.example',
      getAccessToken: () => token,
      refreshAccessToken,
      authorizedFetch: vi.fn(async () => makeTimelineResponse({ messages: [], latest_seq: 0, has_more: false })),
      createWebSocket: (url) => {
        const ws = new FakeWebSocket(url)
        sockets.push(ws)
        return ws
      },
      random: () => 0.5,
    })

    session.connect()
    expect(sockets).toHaveLength(1)
    sockets[0]!.open()
    sockets[0]!.drop(4401)

    await flushMicrotasks()
    expect(refreshAccessToken).toHaveBeenCalledTimes(1)
    expect(session.getState().connectionStatus).toBe('reconnecting')

    // After backoff delay, it retries connecting automatically
    await vi.advanceTimersByTimeAsync(1_500)
    expect(sockets).toHaveLength(2)

    // When token is actually cleared (revoked), 4401 stops reconnecting
    token = null
    sockets[1]!.drop(4401)
    await flushMicrotasks()
    expect(session.getState().connectionStatus).toBe('disconnected')

    session.dispose()
  })
})

describe('FloatingStatusStage compact collapse and inline Retry control', () => {
  it('collapses Peeking Center Stage into compact horizontal header on Embarrassed retry and emits retry', async () => {
    const wrapper = mount(FloatingStatusStage, {
      props: {
        layout: 'center',
        visible: true,
        mascotState: 'embarrassed',
        stageText: 'Connection timed out. Purrcy lost track of the response.',
        spriteUrl: '/mascot/embarrassed.webp',
        activeTurnId: null,
        retryAvailable: true,
      },
    })

    const stage = wrapper.find('[data-stage-layout="center"]')
    expect(stage.exists()).toBe(true)
    expect(stage.attributes('data-stage-compact')).toBe('true')

    const retryBtn = wrapper.find('button[data-testid="stage-retry-btn"]')
    expect(retryBtn.exists()).toBe(true)
    await retryBtn.trigger('click')
    expect(wrapper.emitted('retry')).toHaveLength(1)
  })

  it.each<StageLayout>(['dock', 'pill'])(
    'renders inline Retry button in %s layout when retryAvailable is true',
    async (layout) => {
      const wrapper = mount(FloatingStatusStage, {
        props: {
          layout,
          visible: true,
          mascotState: 'embarrassed',
          stageText: 'Connection timed out.',
          spriteUrl: '/mascot/embarrassed.webp',
          activeTurnId: null,
          retryAvailable: true,
        },
      })

      const retryBtn = wrapper.find('button[data-testid="stage-retry-btn"]')
      expect(retryBtn.exists()).toBe(true)
      await retryBtn.trigger('click')
      expect(wrapper.emitted('retry')).toHaveLength(1)
    },
  )
})
