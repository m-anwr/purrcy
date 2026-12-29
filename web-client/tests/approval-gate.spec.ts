import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ApprovalGateCard from '../app/components/ApprovalGateCard.vue'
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
import { DOZING_IDLE_MS } from '../app/utils/timeline'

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

describe('RealtimeSession Approval Gate Queue & Watchdog', () => {
  it('hydrates pendingApprovals, pauses 15s/35s watchdog during Alert while keeping pings alive, and sends approval.respond', () => {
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
      pending_approvals: [],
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
      source: 'turn',
      turn_id: 'turn_1',
      background_task_id: null,
      background_task_title: null,
      tool_name: 'shell_run',
      action_summary: 'Run shell command: ls -la',
      detail: '$ ls -la',
      expires_at: '2026-12-14T12:05:00Z',
    })

    const gateState = session.getState()
    expect(gateState.timeline.mascotState).toBe('alert')
    expect(gateState.timeline.pendingApprovals).toEqual([
      {
        approval_id: 'apr_1',
        kind: 'approval',
        source: 'turn',
        turn_id: 'turn_1',
        background_task_id: null,
        background_task_title: null,
        tool_name: 'shell_run',
        action_summary: 'Run shell command: ls -la',
        detail: '$ ls -la',
        expires_at: '2026-12-14T12:05:00Z',
        handoff_state: null,
        handoff_error: null,
        grant_scope_label: null,
        standing_grant_label: null,
        task_grant_label: null,
        risk_badge: null,
      },
    ])
    expect(gateState.timeline.pendingApproval?.approval_id).toBe('apr_1')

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

    // Server broadcasts approval.resolved -> clears pendingApprovals and resumes watchdog
    activeWs!.emitServerEvent({
      type: 'approval.resolved',
      approval_id: 'apr_1',
      decision: 'approve',
      source: 'turn',
      turn_id: 'turn_1',
    })
    expect(session.getState().timeline.pendingApprovals).toEqual([])
    expect(session.getState().timeline.pendingApproval).toBeNull()

    vi.advanceTimersByTime(WATCHDOG_SOFT_MS)
    expect(session.getState().timeline.watchdogSlow).toBe(true)

    session.dispose()
  })

  it('hydrates pending_approvals directly from session.snapshot on reconnect with foreground precedence', () => {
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
      pending_approvals: [
        {
          approval_id: 'apr_bg_1',
          source: 'background_task',
          turn_id: null,
          background_task_id: 'bg_1',
          background_task_title: 'Run tests',
          tool_name: 'shell_run',
          action_summary: 'Run shell command: pytest',
          detail: '$ pytest',
          expires_at: null,
        },
        {
          approval_id: 'apr_snap',
          source: 'turn',
          turn_id: 'turn_2',
          background_task_id: null,
          background_task_title: null,
          tool_name: 'file_write',
          action_summary: 'Write file notes.md (12 bytes)',
          detail: 'path: notes.md\n---\nHello world!',
          expires_at: '2026-12-14T12:05:00Z',
        },
      ],
    })

    const state = session.getState().timeline
    expect(state.pendingApprovals.map((a) => a.approval_id)).toEqual(['apr_snap', 'apr_bg_1'])
    expect(state.pendingApproval?.approval_id).toBe('apr_snap')
    expect(state.pendingApproval?.tool_name).toBe('file_write')
    session.dispose()
  })

  it('orders foreground ahead of background gates, keeps background-only gate visible without arming watchdog or dozing', () => {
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
      pending_approvals: [],
    })

    // Background gate arrives while foreground is idle
    activeWs!.emitServerEvent({
      type: 'approval.request',
      approval_id: 'apr_bg_1',
      source: 'background_task',
      turn_id: null,
      background_task_id: 'bg_1',
      background_task_title: 'Build frontend',
      tool_name: 'shell_run',
      action_summary: 'Run shell command: pnpm build',
      detail: '$ pnpm build',
      expires_at: null,
    })

    const idleBgState = session.getState().timeline
    expect(idleBgState.activeTurnId).toBeNull()
    expect(idleBgState.stageVisible).toBe(true)
    expect(idleBgState.mascotState).toBe('alert')
    expect(idleBgState.pendingApprovals.map((a) => a.approval_id)).toEqual(['apr_bg_1'])

    // Advance past both watchdog and dozing timers: must stay alert & visible, no watchdog timeout
    vi.advanceTimersByTime(DOZING_IDLE_MS + WATCHDOG_HARD_MS)
    const afterLongWait = session.getState()
    expect(afterLongWait.connectionStatus).toBe('connected')
    expect(afterLongWait.timeline.watchdogSlow).toBe(false)
    expect(afterLongWait.timeline.retryAvailable).toBe(false)
    expect(afterLongWait.timeline.stageVisible).toBe(true)
    expect(afterLongWait.timeline.mascotState).toBe('alert')

    // Foreground Turn gate arrives while background gate is still queued -> foreground takes head
    activeWs!.emitServerEvent({
      type: 'approval.request',
      approval_id: 'apr_fg_1',
      source: 'turn',
      turn_id: 'turn_9',
      background_task_id: null,
      background_task_title: null,
      tool_name: 'file_write',
      action_summary: 'Write file a.txt',
      detail: 'path: a.txt',
      expires_at: '2026-12-14T12:10:00Z',
    })
    expect(session.getState().timeline.pendingApprovals.map((a) => a.approval_id)).toEqual([
      'apr_fg_1',
      'apr_bg_1',
    ])
    expect(session.getState().timeline.pendingApproval?.approval_id).toBe('apr_fg_1')

    // Resolving foreground gate exposes the queued background gate next
    activeWs!.emitServerEvent({
      type: 'approval.resolved',
      approval_id: 'apr_fg_1',
      decision: 'approve',
      source: 'turn',
      turn_id: 'turn_9',
    })
    expect(session.getState().timeline.pendingApprovals.map((a) => a.approval_id)).toEqual([
      'apr_bg_1',
    ])
    expect(session.getState().timeline.pendingApproval?.approval_id).toBe('apr_bg_1')

    session.dispose()
  })

  it('commits intermediate pre-gate timeline.message (is_final=false) without ending the active Turn', () => {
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
      pending_approvals: [],
    })

    session.sendPrompt('Yes launch the timer')
    activeWs!.emitServerEvent({
      type: 'token.delta',
      turn_id: 'turn_split_1',
      delta: 'Launching for real this time.',
    })
    expect(session.getState().timeline.streamingText).toBe('Launching for real this time.')

    // Intermediate pre-gate message commits to Timeline, clears streamingText, keeps Turn active
    activeWs!.emitServerEvent({
      type: 'timeline.message',
      seq: 2,
      message_id: 'msg_pre_1',
      turn_id: 'turn_split_1',
      role: 'assistant',
      content: 'Launching for real this time.',
      created_at: '2026-12-15T12:41:01Z',
      client_msg_id: null,
      is_final: false,
    })

    const midState = session.getState().timeline
    expect(midState.activeTurnId).toBe('turn_split_1')
    expect(midState.streamingText).toBe('')
    expect(midState.messages.map((m) => m.content)).toEqual(['Launching for real this time.'])

    // Approval Gate opens and expires
    activeWs!.emitServerEvent({
      type: 'status.update',
      turn_id: 'turn_split_1',
      mascot_state: 'alert',
      stage_text: 'Needs your approval',
      started_at: '2026-12-15T12:41:00Z',
    })
    activeWs!.emitServerEvent({
      type: 'approval.request',
      approval_id: 'apr_split_1',
      source: 'turn',
      turn_id: 'turn_split_1',
      background_task_id: null,
      background_task_title: null,
      tool_name: 'shell_run',
      action_summary: 'Run shell command: sleep 120',
      detail: '$ sleep 120',
      expires_at: '2026-12-15T12:46:01Z',
    })
    activeWs!.emitServerEvent({
      type: 'approval.resolved',
      approval_id: 'apr_split_1',
      decision: 'expired',
      source: 'turn',
      turn_id: 'turn_split_1',
    })

    // Post-expiry message streams and finalizes the Turn
    activeWs!.emitServerEvent({
      type: 'token.delta',
      turn_id: 'turn_split_1',
      delta: 'Approval expired.',
    })
    activeWs!.emitServerEvent({
      type: 'timeline.message',
      seq: 3,
      message_id: 'msg_post_1',
      turn_id: 'turn_split_1',
      role: 'assistant',
      content: 'Approval expired.',
      created_at: '2026-12-15T12:47:00Z',
      client_msg_id: null,
      is_final: true,
    })

    const finalState = session.getState().timeline
    expect(finalState.activeTurnId).toBeNull()
    expect(finalState.streamingText).toBe('')
    expect(finalState.messages.map((m) => m.content)).toEqual([
      'Launching for real this time.',
      'Approval expired.',
    ])

    session.dispose()
  })
})

describe('FloatingStatusStage inline Approval Gate UI', () => {
  const sampleApproval: PendingApprovalSnapshot = {
    approval_id: 'apr_ui_1',
    source: 'turn',
    turn_id: 'turn_ui_1',
    background_task_id: null,
    background_task_title: null,
    tool_name: 'shell_run',
    action_summary: 'Run shell command: git status',
    detail: '$ git status',
    expires_at: '2026-12-14T12:05:00Z',
  }

  const bgApproval: PendingApprovalSnapshot = {
    approval_id: 'apr_bg_ui',
    source: 'background_task',
    turn_id: null,
    background_task_id: 'bg_42',
    background_task_title: 'Refactor auth module',
    tool_name: 'file_write',
    action_summary: 'Write file auth.ts (120 bytes)',
    detail: 'path: auth.ts',
    expires_at: null,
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
          pendingApprovals: [sampleApproval],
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
      expect(wrapper.find('[data-testid="approval-task-title"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="approval-queue-count"]').exists()).toBe(false)

      await wrapper.find('[data-testid="approval-approve-btn"]').trigger('click')
      expect(wrapper.emitted('approve')).toEqual([['apr_ui_1']])

      await wrapper.find('[data-testid="approval-reject-btn"]').trigger('click')
      expect(wrapper.emitted('reject')).toEqual([['apr_ui_1']])
    },
  )

  it.each<StageLayout>(['center', 'dock', 'pill'])(
    'renders background task title badge and queue count when multiple gates are pending in %s layout',
    async (layout) => {
      const wrapper = mount(FloatingStatusStage, {
        props: {
          layout,
          visible: true,
          mascotState: 'alert',
          stageText: 'Needs your approval',
          spriteUrl: '/mascot/alert.webp',
          activeTurnId: null,
          pendingApprovals: [bgApproval, sampleApproval],
        },
      })

      expect(wrapper.find('[data-testid="approval-task-title"]').text()).toContain(
        'Refactor auth module',
      )
      expect(wrapper.find('[data-testid="approval-queue-count"]').text()).toContain('1 of 2')

      await wrapper.find('[data-testid="approval-approve-btn"]').trigger('click')
      expect(wrapper.emitted('approve')).toEqual([['apr_bg_ui']])
    },
  )
})

describe('ApprovalGateCard Routine access audit', () => {
  it.each(['routine_create', 'routine_edit'] as const)(
    'displays Android capabilities, personal context, and pinned device on %s approvals',
    (toolName) => {
      const approval: PendingApprovalSnapshot = {
        approval_id: `apr_${toolName}`,
        source: 'turn',
        turn_id: 'turn_routine_1',
        background_task_id: null,
        background_task_title: null,
        tool_name: toolName,
        action_summary: `${toolName === 'routine_create' ? 'Create' : 'Edit'} Routine "Hourly sweep"`,
        detail: JSON.stringify(
          {
            proposed_settings: {
              name: 'Hourly sweep',
              brief: 'Check notifications, calendar, and recent context.',
              interval_minutes: 60,
              timezone: 'Africa/Cairo',
              allowed_android_capabilities: [
                'notifications',
                'device_status',
                'location',
                'calendar',
                'contacts',
                'sms',
                'call_log',
              ],
              allow_memory_context: true,
              device_id: 'dev_pixel9',
            },
            next_run_preview: '2026-12-29T15:00:00+02:00',
          },
          null,
          2,
        ),
        expires_at: '2026-12-29T14:15:00Z',
      }

      const wrapper = mount(ApprovalGateCard, {
        props: { approval, showSummary: true },
      })

      const androidSection = wrapper.get('[data-testid="routine-approval-android-capabilities"]')
      for (const label of [
        'Notifications',
        'Device status',
        'Location',
        'Calendar',
        'Contacts',
        'SMS',
        'Call log',
      ]) {
        expect(androidSection.text()).toContain(label)
      }

      expect(wrapper.get('[data-testid="routine-approval-memory-context"]').text()).toContain(
        'Memory & recent Timeline context',
      )
      expect(wrapper.get('[data-testid="routine-approval-pinned-device"]').text()).toContain(
        'dev_pixel9',
      )
    },
  )

  it('omits routine access audit section when capabilities, memory context, and device_id are empty or default', () => {
    const approval: PendingApprovalSnapshot = {
      approval_id: 'apr_routine_minimal',
      source: 'turn',
      turn_id: 'turn_routine_2',
      background_task_id: null,
      background_task_title: null,
      tool_name: 'routine_create',
      action_summary: 'Create Routine "Daily scratch check"',
      detail: JSON.stringify(
        {
          proposed_settings: {
            name: 'Daily scratch check',
            brief: 'Check events.ics.',
            cron: '0 10 * * *',
            timezone: 'UTC',
            allowed_android_capabilities: [],
            allow_memory_context: false,
            device_id: null,
          },
          next_run_preview: '2026-12-30T10:00:00+00:00',
        },
        null,
        2,
      ),
      expires_at: '2026-12-29T14:15:00Z',
    }

    const wrapper = mount(ApprovalGateCard, {
      props: { approval, showSummary: true },
    })

    expect(wrapper.find('[data-testid="routine-approval-access"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="routine-approval-android-capabilities"]').exists()).toBe(
      false,
    )
    expect(wrapper.find('[data-testid="routine-approval-memory-context"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="routine-approval-pinned-device"]').exists()).toBe(false)
  })
})
