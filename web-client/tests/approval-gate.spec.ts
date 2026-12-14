import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import FloatingStatusStage from '../app/components/FloatingStatusStage.vue'
import type { PendingApprovalSnapshot } from '../app/types/generated/types.gen'
import {
  PING_INTERVAL_MS,
  RealtimeSession,
  WATCHDOG_HARD_MS,
  WATCHDOG_SOFT_MS,
  type WebSocketLike,
} from '../app/utils/realtimeSession'
import type { StageLayout } from '../app/utils/stageLayout'

class MockWebSocket implements WebSocketLike {
  readyState = 1
  sent: string[] = []
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null

  send(data: string): void {
    this.sent.push(data)
  }

  close(code = 1000, reason = ''): void {
    this.readyState = 3
    this.onclose?.({ code, reason } as CloseEvent)
  }

  emitOpen(): void {
    this.readyState = 1
    this.onopen?.({} as Event)
  }

  emitServerEvent(payload: unknown): void {
    this.onmessage?.({ data: JSON.stringify(payload) } as MessageEvent)
  }
}

afterEach(() => {
  vi.useRealTimers()
})

describe('RealtimeSession Approval Gate & Watchdog', () => {
  it('hydrates pendingApproval, pauses 15s/35s watchdog during Alert while keeping pings alive, and sends approval.respond', () => {
    vi.useFakeTimers()
    let activeWs: MockWebSocket | null = null

    const session = new RealtimeSession({
      getHostUrl: () => 'http://127.0.0.1:8787',
      getAccessToken: () => 'jwt-token',
      refreshAccessToken: async () => false,
      authorizedFetch: async () =>
        new Response(JSON.stringify({ messages: [], latest_seq: 0, has_more: false }), {
          status: 200,
        }),
      createWebSocket: () => {
        activeWs = new MockWebSocket()
        return activeWs
      },
    })

    session.connect()
    activeWs!.emitOpen()
    activeWs!.emitServerEvent({
      type: 'session.snapshot',
      latest_seq: 0,
    })

    session.sendPrompt('Run command')
    activeWs!.emitServerEvent({
      type: 'status.update',
      turn_id: 'turn_1',
      mascot_state: 'alert',
      stage_text: 'Needs your approval',
      started_at: '2026-12-14T12:00:00Z',
    })
    activeWs!.emitServerEvent({
      type: 'approval.request',
      approval_id: 'apr_1',
      turn_id: 'turn_1',
      tool_name: 'shell_run',
      action_summary: 'Run shell command: ls -la',
      detail: '$ ls -la',
    })

    const gateState = session.getState()
    expect(gateState.timeline.mascotState).toBe('alert')
    expect(gateState.timeline.pendingApproval).toEqual({
      approval_id: 'apr_1',
      turn_id: 'turn_1',
      tool_name: 'shell_run',
      action_summary: 'Run shell command: ls -la',
      detail: '$ ls -la',
    })

    // Advance well past 35s hard timeout: watchdog must remain paused while pings continue
    vi.advanceTimersByTime(WATCHDOG_HARD_MS + PING_INTERVAL_MS * 2)
    const afterWait = session.getState()
    expect(afterWait.connectionStatus).toBe('connected')
    expect(afterWait.timeline.watchdogSlow).toBe(false)
    expect(afterWait.timeline.retryAvailable).toBe(false)
    expect(afterWait.timeline.pendingApproval?.approval_id).toBe('apr_1')

    const pings = activeWs!.sent
      .map((s) => JSON.parse(s) as { type: string })
      .filter((e) => e.type === 'ping')
    expect(pings.length).toBeGreaterThanOrEqual(7)

    // Respond approve
    expect(session.respondApproval('apr_1', 'approve')).toBe(true)
    const sentEvents = activeWs!.sent.map((s) => JSON.parse(s) as Record<string, unknown>)
    expect(sentEvents.at(-1)).toEqual({
      type: 'approval.respond',
      approval_id: 'apr_1',
      decision: 'approve',
    })

    // Server broadcasts approval.resolved -> clears pendingApproval and resumes watchdog
    activeWs!.emitServerEvent({
      type: 'approval.resolved',
      approval_id: 'apr_1',
      decision: 'approve',
    })
    expect(session.getState().timeline.pendingApproval).toBeNull()

    vi.advanceTimersByTime(WATCHDOG_SOFT_MS)
    expect(session.getState().timeline.watchdogSlow).toBe(true)

    session.dispose()
  })

  it('hydrates pending_approval directly from session.snapshot on reconnect', () => {
    let activeWs: MockWebSocket | null = null
    const session = new RealtimeSession({
      getHostUrl: () => 'http://127.0.0.1:8787',
      getAccessToken: () => 'jwt-token',
      refreshAccessToken: async () => false,
      authorizedFetch: async () =>
        new Response(JSON.stringify({ messages: [], latest_seq: 0, has_more: false }), {
          status: 200,
        }),
      createWebSocket: () => {
        activeWs = new MockWebSocket()
        return activeWs
      },
    })

    session.connect()
    activeWs!.emitOpen()
    activeWs!.emitServerEvent({
      type: 'session.snapshot',
      latest_seq: 0,
      turn_id: 'turn_2',
      mascot_state: 'alert',
      stage_text: 'Needs your approval',
      pending_approval: {
        approval_id: 'apr_snap',
        turn_id: 'turn_2',
        tool_name: 'file_write',
        action_summary: 'Write file notes.md (12 bytes)',
        detail: 'path: notes.md\n---\nHello world!',
      },
    })

    expect(session.getState().timeline.pendingApproval?.approval_id).toBe('apr_snap')
    expect(session.getState().timeline.pendingApproval?.tool_name).toBe('file_write')
    session.dispose()
  })
})

describe('FloatingStatusStage inline Approval Gate UI', () => {
  const sampleApproval: PendingApprovalSnapshot = {
    approval_id: 'apr_ui_1',
    turn_id: 'turn_ui_1',
    tool_name: 'shell_run',
    action_summary: 'Run shell command: git status',
    detail: '$ git status',
  }

  it.each<StageLayout>(['center', 'dock', 'pill'])(
    'renders tool name, summary, monospace preview, and Approve/Reject actions in %s layout',
    async (layout) => {
      const wrapper = mount(FloatingStatusStage, {
        props: {
          layout,
          visible: true,
          mascotState: 'alert',
          stageText: 'Needs your approval',
          spriteUrl: '/mascot/alert.webp',
          activeTurnId: 'turn_ui_1',
          elapsedLabel: '4s',
          pendingApproval: sampleApproval,
        },
      })

      if (layout === 'center') {
        expect(wrapper.find('[data-stage-layout="center"]').attributes('data-stage-compact')).toBe(
          'true',
        )
      }

      expect(wrapper.find('[data-testid="approval-tool-name"]').text()).toBe('shell_run')
      expect(wrapper.find('[data-testid="approval-summary"]').text()).toContain('git status')
      expect(wrapper.find('[data-testid="approval-detail"]').text()).toBe('$ git status')

      await wrapper.find('[data-testid="approval-approve-btn"]').trigger('click')
      expect(wrapper.emitted('approve')).toEqual([['apr_ui_1']])

      await wrapper.find('[data-testid="approval-reject-btn"]').trigger('click')
      expect(wrapper.emitted('reject')).toEqual([['apr_ui_1']])
    },
  )
})
