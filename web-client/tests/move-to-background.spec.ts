import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import FloatingStatusStage from '../app/components/FloatingStatusStage.vue'
import { canMoveTurnToBackground } from '../app/utils/timeline'
import type { BackgroundTaskSnapshot, PendingApprovalSnapshot } from '../app/types/generated/types.gen'
import {
  RealtimeSession,
  WATCHDOG_HARD_MS,
  type WebSocketLike,
} from '../app/utils/realtimeSession'

class MockWebSocket implements WebSocketLike {
  readyState = 0
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  sent: string[] = []
  closed = false

  send(data: string): void {
    this.sent.push(data)
  }

  close(_code?: number, _reason?: string): void {
    this.closed = true
    this.readyState = 3
  }

  open(): void {
    this.readyState = 1
    this.onopen?.(new Event('open'))
  }

  receive(payload: unknown): void {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(payload) }))
  }
}

function createConnectedSession() {
  const sockets: MockWebSocket[] = []
  const session = new RealtimeSession({
    getHostUrl: () => 'http://127.0.0.1:8787',
    getAccessToken: () => 'tok_1',
    refreshAccessToken: async () => false,
    authorizedFetch: async () =>
      new Response(JSON.stringify({ messages: [], latest_seq: 0, has_more: false })),
    createWebSocket: () => {
      const ws = new MockWebSocket()
      sockets.push(ws)
      return ws
    },
  })
  session.connect()
  const ws = sockets[0]!
  ws.open()
  ws.receive({
    type: 'session.snapshot',
    latest_seq: 0,
    turn_id: null,
    mascot_state: null,
    stage_text: null,
    buffered_text: null,
    pending_approvals: [],
    active_background_tasks: [],
  })
  return { session, ws }
}

function makePromotedTask(overrides: Partial<BackgroundTaskSnapshot> = {}): BackgroundTaskSnapshot {
  return {
    task_id: 'bg_promoted_1',
    kind: 'agent',
    title: 'Analyze the repository',
    status: 'running',
    origin_turn_id: 'turn_1',
    progress_preview: 'Thinking...',
    result_summary: null,
    exit_code: null,
    error_message: null,
    created_at: '2026-01-01T00:00:00Z',
    started_at: '2026-01-01T00:00:00Z',
    completed_at: null,
    ...overrides,
  }
}

describe('Move active foreground Turn to background', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('sends turn.background before first token.delta and transitions smoothly into background pill state', async () => {
    vi.useFakeTimers()
    const { session, ws } = createConnectedSession()

    session.sendPrompt('Analyze the repository')
    ws.receive({
      type: 'status.update',
      turn_id: 'turn_1',
      mascot_state: 'thinking',
      stage_text: 'Thinking...',
      started_at: '2026-01-01T00:00:00Z',
    })

    // Before first token.delta: backgroundTurn sends turn.background
    expect(session.backgroundTurn()).toBe(true)
    const sentEvents = ws.sent.map((raw) => JSON.parse(raw) as Record<string, unknown>)
    expect(sentEvents).toContainEqual({ type: 'turn.background', turn_id: 'turn_1' })

    // Host Node broadcasts background.updated followed by synthetic assistant timeline.message
    ws.receive({
      type: 'background.updated',
      task: makePromotedTask(),
    })
    ws.receive({
      type: 'timeline.message',
      seq: 2,
      message_id: 'msg_ack_1',
      turn_id: 'turn_1',
      role: 'assistant',
      content: 'Moved "Analyze the repository" to the background — I\'ll follow up here once it\'s done.',
      created_at: '2026-01-01T00:00:02Z',
      client_msg_id: null,
    })

    const state = session.getState().timeline
    expect(state.activeTurnId).toBeNull()
    expect(state.mascotState).toBe('executing')
    expect(state.stageVisible).toBe(true)
    expect(state.activeBackgroundTasks).toHaveLength(1)
    expect(state.messages.some((m) => m.message_id === 'msg_ack_1')).toBe(true)

    // Foreground Turn watchdog must be disarmed after promotion
    vi.advanceTimersByTime(WATCHDOG_HARD_MS + 5_000)
    expect(session.getState().timeline.retryAvailable).toBe(false)

    // FloatingStatusStage transitions into pill layout with active background task
    const wrapper = mount(FloatingStatusStage, {
      props: {
        layout: 'center',
        visible: state.stageVisible,
        mascotState: state.mascotState,
        stageText: state.stageText,
        spriteUrl: state.activeSpriteUrl,
        activeTurnId: state.activeTurnId,
        canMoveToBackground: Boolean(state.activeTurnId && !state.streamingText),
        pendingApprovals: state.pendingApprovals,
        activeBackgroundTasks: state.activeBackgroundTasks,
      },
    })
    expect(wrapper.find('[data-stage-layout="pill"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="move-to-background-btn"]').exists()).toBe(false)
    session.dispose()
  })

  it('hides and refuses Move to background once the Turn has started its own Background Task', () => {
    const { session, ws } = createConnectedSession()

    session.sendPrompt('Remind me in 2 minutes about the kettle')
    ws.receive({
      type: 'status.update',
      turn_id: 'turn_timer_1',
      mascot_state: 'executing',
      stage_text: 'Running shell command...',
      started_at: '2026-01-01T00:00:00Z',
    })
    ws.receive({
      type: 'background.updated',
      task: {
        task_id: 'bg_shell_1',
        kind: 'shell',
        title: 'Kettle reminder (2 min)',
        status: 'running',
        origin_turn_id: 'turn_timer_1',
        progress_preview: '',
        result_summary: null,
        exit_code: null,
        error_message: null,
        created_at: '2026-01-01T00:00:01Z',
        started_at: '2026-01-01T00:00:01Z',
        completed_at: null,
      },
    })

    const state = session.getState().timeline
    expect(
      canMoveTurnToBackground(
        state.messages,
        state.activeTurnId,
        state.streamingText,
        state.activeBackgroundTasks,
      ),
    ).toBe(false)

    const sentBefore = ws.sent.length
    expect(session.backgroundTurn()).toBe(false)
    expect(ws.sent.length).toBe(sentBefore)
    session.dispose()
  })

  it('refuses backgroundTurn once token.delta streaming has begun', () => {
    const { session, ws } = createConnectedSession()

    session.sendPrompt('Say hello')
    ws.receive({
      type: 'status.update',
      turn_id: 'turn_stream_1',
      mascot_state: 'thinking',
      stage_text: 'Thinking...',
      started_at: '2026-01-01T00:00:00Z',
    })
    ws.receive({
      type: 'token.delta',
      turn_id: 'turn_stream_1',
      delta: 'Hello ',
    })

    const sentBefore = ws.sent.length
    expect(session.backgroundTurn()).toBe(false)
    expect(ws.sent.length).toBe(sentBefore)
    session.dispose()
  })

  it('preserves a promoted Approval Gate in background pill state when moved mid-approval', () => {
    vi.useFakeTimers()
    const { session, ws } = createConnectedSession()

    session.sendPrompt('Write report.md')
    ws.receive({
      type: 'status.update',
      turn_id: 'turn_apr_1',
      mascot_state: 'alert',
      stage_text: 'Needs your approval',
      started_at: '2026-01-01T00:00:00Z',
    })
    ws.receive({
      type: 'approval.request',
      approval_id: 'apr_fg_1',
      source: 'turn',
      turn_id: 'turn_apr_1',
      background_task_id: null,
      background_task_title: null,
      tool_name: 'file_write',
      action_summary: 'Write file report.md',
      detail: 'path: report.md',
      expires_at: '2026-01-01T00:05:00Z',
    })

    expect(session.backgroundTurn()).toBe(true)

    // Host Node broadcasts promoted background task, promoted approval gate, and synthetic ack
    ws.receive({
      type: 'background.updated',
      task: makePromotedTask({
        task_id: 'bg_apr_1',
        title: 'Write report.md',
        status: 'awaiting_approval',
        origin_turn_id: 'turn_apr_1',
      }),
    })
    ws.receive({
      type: 'approval.request',
      approval_id: 'apr_fg_1',
      source: 'background_task',
      turn_id: 'turn_apr_1',
      background_task_id: 'bg_apr_1',
      background_task_title: 'Write report.md',
      tool_name: 'file_write',
      action_summary: 'Write file report.md',
      detail: 'path: report.md',
      expires_at: null,
    })
    ws.receive({
      type: 'timeline.message',
      seq: 3,
      message_id: 'msg_ack_apr',
      turn_id: 'turn_apr_1',
      role: 'assistant',
      content: 'Moved "Write report.md" to the background — I\'ll follow up here once it\'s done.',
      created_at: '2026-01-01T00:00:03Z',
      client_msg_id: null,
    })

    const state = session.getState().timeline
    expect(state.activeTurnId).toBeNull()
    expect(state.mascotState).toBe('alert')
    expect(state.pendingApprovals).toHaveLength(1)
    expect(state.pendingApprovals[0]?.source).toBe('background_task')
    expect(state.pendingApprovals[0]?.background_task_title).toBe('Write report.md')
    expect(state.pendingApprovals[0]?.expires_at).toBeNull()

    const wrapper = mount(FloatingStatusStage, {
      props: {
        layout: 'center',
        visible: state.stageVisible,
        mascotState: state.mascotState,
        stageText: state.stageText,
        spriteUrl: state.activeSpriteUrl,
        activeTurnId: state.activeTurnId,
        canMoveToBackground: false,
        pendingApprovals: state.pendingApprovals,
        activeBackgroundTasks: state.activeBackgroundTasks,
      },
    })
    expect(wrapper.find('[data-stage-layout="pill"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="approval-task-title"]').text()).toBe('Write report.md')
    session.dispose()
  })

  it('shows Move to background across layouts before token.delta and hides it once streaming begins', async () => {
    const fgGate: PendingApprovalSnapshot = {
      approval_id: 'apr_1',
      source: 'turn',
      turn_id: 'turn_1',
      background_task_id: null,
      background_task_title: null,
      tool_name: 'file_write',
      action_summary: 'Write notes.md',
      detail: 'path: notes.md',
      expires_at: '2026-01-01T00:05:00Z',
    }

    for (const layout of ['center', 'dock', 'pill'] as const) {
      const wrapper = mount(FloatingStatusStage, {
        props: {
          layout,
          visible: true,
          mascotState: 'thinking',
          stageText: 'Thinking...',
          spriteUrl: '/mascot/thinking.webp',
          activeTurnId: 'turn_1',
          canMoveToBackground: true,
        },
      })
      const btn = wrapper.find('[data-testid="move-to-background-btn"]')
      expect(btn.exists(), `expected button in ${layout} layout`).toBe(true)
      await btn.trigger('click')
      expect(wrapper.emitted('moveToBackground')).toHaveLength(1)

      // Hide as soon as token.delta streaming begins (canMoveToBackground -> false)
      await wrapper.setProps({ canMoveToBackground: false })
      expect(wrapper.find('[data-testid="move-to-background-btn"]').exists()).toBe(false)
    }

    // Hidden while waiting on an Approval Gate across layouts
    for (const layout of ['center', 'dock', 'pill'] as const) {
      const alertWrapper = mount(FloatingStatusStage, {
        props: {
          layout,
          visible: true,
          mascotState: 'alert',
          stageText: 'Needs your approval',
          spriteUrl: '/mascot/alert.webp',
          activeTurnId: 'turn_1',
          canMoveToBackground: true,
          pendingApprovals: [fgGate],
        },
      })
      expect(
        alertWrapper.find('[data-testid="move-to-background-btn"]').exists(),
        `expected button hidden on approval card in ${layout} layout`,
      ).toBe(false)
    }
  })
})
