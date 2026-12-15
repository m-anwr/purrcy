import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import FloatingStatusStage from '../app/components/FloatingStatusStage.vue'
import type { BackgroundTaskSnapshot, PendingApprovalSnapshot } from '../app/types/generated/types.gen'
import { TimelineController } from '../app/utils/timeline'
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

function makeAgentTask(overrides: Partial<BackgroundTaskSnapshot> = {}): BackgroundTaskSnapshot {
  return {
    task_id: 'bg_agent_1',
    kind: 'agent',
    title: 'Write report',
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

describe('Autonomous Agent Task mid-flight Approval Gates', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('pauses on labeled background Approval Gate without watchdog expiry and returns to executing on approve', () => {
    vi.useFakeTimers()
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
      active_background_tasks: [makeAgentTask()],
    })

    // Agent Task pauses mid-flight for a file_write approval gate (expires_at = null)
    ws.receive({
      type: 'background.updated',
      task: makeAgentTask({
        status: 'awaiting_approval',
        progress_preview: 'Waiting for approval: file_write',
      }),
    })
    ws.receive({
      type: 'approval.request',
      approval_id: 'apr_agent_1',
      source: 'background_task',
      turn_id: null,
      background_task_id: 'bg_agent_1',
      background_task_title: 'Write report',
      tool_name: 'file_write',
      action_summary: 'Write file report.md (20 bytes)',
      detail: 'path: report.md\n---\n# Report',
      expires_at: null,
    })

    let state = session.getState().timeline
    expect(state.mascotState).toBe('alert')
    expect(state.pendingApprovals).toHaveLength(1)
    expect(state.pendingApprovals[0]?.background_task_title).toBe('Write report')
    expect(state.pendingApprovals[0]?.expires_at).toBeNull()

    // Foreground Turn watchdog must NOT fire even after waiting far beyond WATCHDOG_HARD_MS
    vi.advanceTimersByTime(WATCHDOG_HARD_MS + 10_000)
    expect(session.getState().timeline.retryAvailable).toBe(false)
    expect(ws.closed).toBe(false)

    // Render FloatingStatusStage and verify labeled Approval Gate in compact pill layout
    const wrapper = mount(FloatingStatusStage, {
      props: {
        layout: 'center',
        visible: state.stageVisible,
        mascotState: state.mascotState,
        stageText: state.stageText,
        spriteUrl: state.activeSpriteUrl,
        activeTurnId: state.activeTurnId,
        pendingApprovals: state.pendingApprovals,
        activeBackgroundTasks: state.activeBackgroundTasks,
      },
    })
    expect(wrapper.find('[data-stage-layout="pill"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="approval-task-title"]').text()).toBe('Write report')
    expect(wrapper.find('[data-testid="approval-tool-name"]').text()).toBe('file_write')

    // Approve gate via session
    session.respondApproval('apr_agent_1', 'approve')
    ws.receive({
      type: 'approval.resolved',
      approval_id: 'apr_agent_1',
      decision: 'approve',
      source: 'background_task',
      turn_id: null,
      background_task_id: 'bg_agent_1',
      background_task_title: 'Write report',
    })
    ws.receive({
      type: 'background.updated',
      task: makeAgentTask({ status: 'running', progress_preview: 'Writing file...' }),
    })

    state = session.getState().timeline
    expect(state.pendingApprovals).toHaveLength(0)
    expect(state.mascotState).toBe('executing')
    expect(state.stageText).toBe('Write report')
    expect(state.stageVisible).toBe(true)

    session.dispose()
  })

  it('restores active foreground Turn mascot state when a mid-flight background Approval Gate resolves', () => {
    const controller = new TimelineController()
    controller.applyServerEvent({
      type: 'background.updated',
      task: makeAgentTask(),
    })
    controller.applyServerEvent({
      type: 'status.update',
      turn_id: 'turn_fg_1',
      mascot_state: 'thinking',
      stage_text: 'Thinking...',
      started_at: '2026-01-01T00:00:00Z',
    })

    const bgApproval: PendingApprovalSnapshot = {
      approval_id: 'apr_bg_mid',
      source: 'background_task',
      turn_id: null,
      background_task_id: 'bg_agent_1',
      background_task_title: 'Write report',
      tool_name: 'file_write',
      action_summary: 'Write file report.md',
      detail: 'path: report.md',
      expires_at: null,
    }
    controller.applyServerEvent({
      type: 'approval.request',
      ...bgApproval,
    })

    expect(controller.getState().mascotState).toBe('alert')
    expect(controller.getState().activeTurnId).toBe('turn_fg_1')

    controller.applyServerEvent({
      type: 'approval.resolved',
      approval_id: 'apr_bg_mid',
      decision: 'approve',
      source: 'background_task',
      turn_id: null,
      background_task_id: 'bg_agent_1',
      background_task_title: 'Write report',
    })

    const after = controller.getState()
    expect(after.pendingApprovals).toHaveLength(0)
    expect(after.activeTurnId).toBe('turn_fg_1')
    expect(after.mascotState).toBe('thinking')
    expect(after.stageText).toBe('Thinking...')

    controller.dispose()
  })
})
