import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import FloatingStatusStage from '../app/components/FloatingStatusStage.vue'
import type { BackgroundTaskSnapshot, PendingApprovalSnapshot } from '../app/types/generated/types.gen'
import { DOZING_IDLE_MS, COMPLETED_DISMISS_MS, TimelineController } from '../app/utils/timeline'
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

function makeTask(overrides: Partial<BackgroundTaskSnapshot> = {}): BackgroundTaskSnapshot {
  return {
    task_id: 'bg_1',
    kind: 'shell',
    title: 'Run pytest suite',
    status: 'running',
    origin_turn_id: 'turn_1',
    progress_preview: '',
    result_summary: null,
    exit_code: null,
    error_message: null,
    created_at: '2026-01-01T00:00:00Z',
    started_at: '2026-01-01T00:00:00Z',
    completed_at: null,
    ...overrides,
  }
}

describe('Background Tasks state in TimelineController & RealtimeSession', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('hydrates active_background_tasks from session.snapshot and keeps stage visible without watchdog or dozing', () => {
    vi.useFakeTimers()
    const sockets: MockWebSocket[] = []
    const session = new RealtimeSession({
      getHostUrl: () => 'http://127.0.0.1:8787',
      getAccessToken: () => 'tok_1',
      refreshAccessToken: async () => false,
      authorizedFetch: async () => new Response(JSON.stringify({ messages: [], latest_seq: 0, has_more: false })),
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
      active_background_tasks: [makeTask({ task_id: 'bg_1', title: 'Build project' })],
    })

    const state = session.getState().timeline
    expect(state.activeBackgroundTasks).toHaveLength(1)
    expect(state.stageVisible).toBe(true)
    expect(state.mascotState).toBe('executing')
    expect(state.stageText).toBe('Build project')

    // Foreground Turn watchdog must NOT fire for idle background tasks
    vi.advanceTimersByTime(WATCHDOG_HARD_MS + 5_000)
    expect(session.getState().timeline.retryAvailable).toBe(false)
    expect(ws.closed).toBe(false)

    // Dozing timer must NOT dismiss the stage while background tasks are active
    vi.advanceTimersByTime(DOZING_IDLE_MS + 5_000)
    expect(session.getState().timeline.stageVisible).toBe(true)
    expect(session.getState().timeline.mascotState).toBe('executing')

    // Second task starts -> label updates to plural count
    ws.receive({
      type: 'background.updated',
      task: makeTask({ task_id: 'bg_2', title: 'Run linter' }),
    })
    expect(session.getState().timeline.activeBackgroundTasks).toHaveLength(2)
    expect(session.getState().timeline.stageText).toBe('2 background tasks')

    // Both tasks finish -> activeBackgroundTasks clears and stage hides
    ws.receive({
      type: 'background.updated',
      task: makeTask({ task_id: 'bg_1', title: 'Build project', status: 'completed', exit_code: 0 }),
    })
    expect(session.getState().timeline.activeBackgroundTasks).toHaveLength(1)
    expect(session.getState().timeline.stageText).toBe('Run linter')

    ws.receive({
      type: 'background.updated',
      task: makeTask({ task_id: 'bg_2', title: 'Run linter', status: 'completed', exit_code: 0 }),
    })
    expect(session.getState().timeline.activeBackgroundTasks).toHaveLength(0)
    expect(session.getState().timeline.stageVisible).toBe(false)

    session.dispose()
  })

  it('clears stale active background tasks when reconciling against REST', async () => {
    const sockets: MockWebSocket[] = []
    const authorizedFetch = vi.fn(async (_host: string, path: string) => {
      if (path.startsWith('/api/background-tasks')) {
        return new Response(JSON.stringify({ tasks: [], total: 0 }))
      }
      return new Response(JSON.stringify({ messages: [], latest_seq: 0, has_more: false }))
    })
    const session = new RealtimeSession({
      getHostUrl: () => 'http://127.0.0.1:8787',
      getAccessToken: () => 'tok_1',
      refreshAccessToken: async () => false,
      authorizedFetch,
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
      active_background_tasks: [makeTask({ task_id: 'bg_stale', title: 'Stale Routine' })],
    })
    expect(session.getState().timeline.activeBackgroundTasks).toHaveLength(1)

    const reconciled = await session.reconcileBackgroundTasks()
    expect(reconciled).toBe(true)
    expect(authorizedFetch).toHaveBeenCalledWith(
      'http://127.0.0.1:8787',
      '/api/background-tasks?active_only=true&limit=100',
      { method: 'GET' },
    )
    expect(session.getState().timeline.activeBackgroundTasks).toHaveLength(0)
    expect(session.getState().timeline.stageVisible).toBe(false)
    session.dispose()
  })

  it('returns to executing background stage when a foreground Turn completes while tasks are running', () => {
    vi.useFakeTimers()
    const controller = new TimelineController()

    controller.applyServerEvent({
      type: 'background.updated',
      task: makeTask({ task_id: 'bg_1', title: 'Long test run' }),
    })
    controller.applyServerEvent({
      type: 'status.update',
      turn_id: 'turn_fg',
      mascot_state: 'thinking',
      stage_text: 'Thinking...',
      started_at: '2026-01-01T00:00:00Z',
    })
    controller.applyServerEvent({
      type: 'token.delta',
      turn_id: 'turn_fg',
      delta: 'Sure, still running!',
    })
    controller.applyServerEvent({
      type: 'timeline.message',
      seq: 2,
      message_id: 'msg_2',
      turn_id: 'turn_fg',
      role: 'assistant',
      content: 'Sure, still running!',
      created_at: '2026-01-01T00:00:01Z',
    })

    // After the 1.2s Completed dismissal timer fires, stage stays visible for the running background task
    vi.advanceTimersByTime(COMPLETED_DISMISS_MS + 50)
    const state = controller.getState()
    expect(state.activeTurnId).toBeNull()
    expect(state.stageVisible).toBe(true)
    expect(state.mascotState).toBe('executing')
    expect(state.stageText).toBe('Long test run')

    controller.dispose()
  })
})

describe('FloatingStatusStage mascot pill & +N bg badge', () => {
  it('forces compact pill layout when foreground is idle and background tasks are active', () => {
    const wrapper = mount(FloatingStatusStage, {
      props: {
        layout: 'center',
        visible: true,
        mascotState: 'executing',
        stageText: 'Build project',
        spriteUrl: '/mascot/executing.webp',
        activeTurnId: null,
        activeBackgroundTasks: [makeTask({ task_id: 'bg_1', title: 'Build project' })],
      },
    })

    expect(wrapper.find('[data-stage-layout="pill"]').exists()).toBe(true)
    expect(wrapper.find('[data-stage-layout="center"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('Build project')
  })

  it('shows +N bg badge alongside foreground Turn in center, dock, and pill layouts', () => {
    const tasks = [
      makeTask({ task_id: 'bg_1', title: 'Build project' }),
      makeTask({ task_id: 'bg_2', title: 'Run tests' }),
    ]

    for (const layout of ['center', 'dock', 'pill'] as const) {
      const wrapper = mount(FloatingStatusStage, {
        props: {
          layout,
          visible: true,
          mascotState: 'thinking',
          stageText: 'Thinking...',
          spriteUrl: '/mascot/thinking.webp',
          activeTurnId: 'turn_active_1',
          activeBackgroundTasks: tasks,
        },
      })

      expect(wrapper.find(`[data-stage-layout="${layout}"]`).exists()).toBe(true)
      const badge = wrapper.find('[data-testid="background-count-badge"]')
      expect(badge.exists()).toBe(true)
      expect(badge.text()).toContain('+2 bg')
    }
  })

  it('stays in compact pill layout with Alert state when a background Approval Gate is pending while idle', () => {
    const approval: PendingApprovalSnapshot = {
      approval_id: 'apr_bg_1',
      source: 'background_task',
      turn_id: null,
      background_task_id: 'bg_1',
      background_task_title: 'Build project',
      tool_name: 'shell_run',
      action_summary: 'Run shell command: npm run build',
      detail: '$ npm run build',
      expires_at: null,
    }
    const wrapper = mount(FloatingStatusStage, {
      props: {
        layout: 'center',
        visible: true,
        mascotState: 'alert',
        stageText: 'Needs your approval',
        spriteUrl: '/mascot/alert.webp',
        activeTurnId: null,
        pendingApprovals: [approval],
        activeBackgroundTasks: [
          makeTask({ task_id: 'bg_1', title: 'Build project', status: 'awaiting_approval' }),
        ],
      },
    })

    expect(wrapper.find('[data-stage-layout="pill"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="approval-gate-card"]').exists()).toBe(true)
  })
})
