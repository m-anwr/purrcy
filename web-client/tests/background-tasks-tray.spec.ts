import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import FloatingStatusStage from '../app/components/FloatingStatusStage.vue'
import BackgroundTaskTraceDrawer from '../app/components/BackgroundTaskTraceDrawer.vue'
import type {
  BackgroundTaskSnapshot,
  BackgroundTaskTraceResponse,
} from '../app/types/generated/types.gen'
import { RealtimeSession, type WebSocketLike } from '../app/utils/realtimeSession'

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
    progress_preview: '12 passed in 3.4s',
    result_summary: null,
    exit_code: null,
    error_message: null,
    created_at: '2026-01-01T00:00:00Z',
    started_at: '2026-01-01T00:00:00Z',
    completed_at: null,
    ...overrides,
  }
}

describe('RealtimeSession.cancelBackgroundTask', () => {
  it('sends background.cancel over WS without affecting an active foreground Turn', () => {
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
      turn_id: 'turn_fg_1',
      mascot_state: 'thinking',
      stage_text: 'Thinking...',
      buffered_text: null,
      pending_approvals: [],
      active_background_tasks: [makeTask({ task_id: 'bg_42', title: 'Long build' })],
    })

    const sent = session.cancelBackgroundTask('bg_42')
    expect(sent).toBe(true)

    const frames = ws.sent.map((raw) => JSON.parse(raw) as Record<string, unknown>)
    expect(frames).toContainEqual({ type: 'background.cancel', task_id: 'bg_42' })
    expect(session.getState().timeline.activeTurnId).toBe('turn_fg_1')

    session.dispose()
  })
})

describe('FloatingStatusStage expandable Background Task tray', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('toggles inline task list from compact pill, displays metadata/preview, and emits cancel & inspect events', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-01-01T00:01:05Z'))

    const tasks = [
      makeTask({
        task_id: 'bg_shell_1',
        kind: 'shell',
        title: 'Run pytest suite',
        status: 'running',
        progress_preview: 'collecting 42 items...',
        started_at: '2026-01-01T00:00:00Z',
      }),
      makeTask({
        task_id: 'bg_agent_2',
        kind: 'agent',
        title: 'Audit auth middleware',
        status: 'awaiting_approval',
        progress_preview: 'Waiting for approval: file_write',
        started_at: '2026-01-01T00:00:50Z',
      }),
    ]

    const wrapper = mount(FloatingStatusStage, {
      props: {
        layout: 'center',
        visible: true,
        mascotState: 'executing',
        stageText: '2 background tasks',
        spriteUrl: '/mascot/executing.webp',
        activeTurnId: null,
        activeBackgroundTasks: tasks,
      },
    })

    expect(wrapper.find('[data-stage-layout="pill"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="background-task-tray"]').exists()).toBe(false)

    // Click pill toggle to expand tray
    const toggle = wrapper.find('[data-testid="background-tray-toggle"]')
    expect(toggle.exists()).toBe(true)
    await toggle.trigger('click')

    const tray = wrapper.find('[data-testid="background-task-tray"]')
    expect(tray.exists()).toBe(true)

    const items = tray.findAll('[data-testid="background-task-item"]')
    expect(items).toHaveLength(2)

    expect(items[0]!.text()).toContain('Run pytest suite')
    expect(items[0]!.find('[data-testid="background-task-kind"]').text()).toContain('shell')
    expect(items[0]!.find('[data-testid="background-task-status"]').text()).toBe('Running')
    expect(items[0]!.find('[data-testid="background-task-elapsed"]').text()).toBe('1m 5s')
    expect(items[0]!.find('[data-testid="background-task-preview"]').text()).toContain(
      'collecting 42 items...',
    )

    expect(items[1]!.text()).toContain('Audit auth middleware')
    expect(items[1]!.find('[data-testid="background-task-kind"]').text()).toContain('agent')
    expect(items[1]!.find('[data-testid="background-task-status"]').text()).toBe('Awaiting approval')
    expect(items[1]!.find('[data-testid="background-task-elapsed"]').text()).toBe('15s')

    // Click Trace on second item
    await items[1]!.find('[data-testid="background-task-trace-btn"]').trigger('click')
    expect(wrapper.emitted('inspectBackgroundTask')).toEqual([['bg_agent_2']])

    // Click Cancel on first item
    await items[0]!.find('[data-testid="background-task-cancel-btn"]').trigger('click')
    expect(wrapper.emitted('cancelBackgroundTask')).toEqual([['bg_shell_1']])
    expect(wrapper.emitted('cancel')).toBeUndefined()

    // Collapse on second click
    await toggle.trigger('click')
    expect(wrapper.find('[data-testid="background-task-tray"]').exists()).toBe(false)

    wrapper.unmount()
  })

  it('toggles inline task list from +N bg badge during an active foreground Turn across all layouts', async () => {
    const tasks = [makeTask({ task_id: 'bg_9', title: 'Build Docker image' })]

    for (const layout of ['center', 'dock', 'pill'] as const) {
      const wrapper = mount(FloatingStatusStage, {
        props: {
          layout,
          visible: true,
          mascotState: 'thinking',
          stageText: 'Thinking...',
          spriteUrl: '/mascot/thinking.webp',
          activeTurnId: 'turn_active',
          activeBackgroundTasks: tasks,
        },
      })

      const badge = wrapper.find('[data-testid="background-count-badge"]')
      expect(badge.exists()).toBe(true)
      await badge.trigger('click')

      const tray = wrapper.find('[data-testid="background-task-tray"]')
      expect(tray.exists()).toBe(true)
      expect(tray.text()).toContain('Build Docker image')

      await tray.find('[data-testid="background-task-cancel-btn"]').trigger('click')
      expect(wrapper.emitted('cancelBackgroundTask')).toEqual([['bg_9']])
      expect(wrapper.emitted('cancel')).toBeUndefined()

      wrapper.unmount()
    }
  })
})

describe('BackgroundTaskTraceDrawer', () => {
  it('fetches and displays sanitized Background Task trace details, output, and Tool Runs', async () => {
    const sampleTrace: BackgroundTaskTraceResponse = {
      task_id: 'bg_trace_1',
      kind: 'shell',
      title: 'Deploy check',
      status: 'running',
      origin_turn_id: 'turn_1',
      brief_or_command: 'echo token=[REDACTED]',
      working_dir: '/home/user/work',
      timeout_seconds: 1800,
      model_used: null,
      progress_preview: 'token=[REDACTED]',
      result_summary: null,
      output_text: 'line 1\ntoken=[REDACTED]',
      exit_code: null,
      error_message: null,
      created_at: '2026-01-01T00:00:00Z',
      started_at: '2026-01-01T00:00:00Z',
      completed_at: null,
      tool_runs: [
        {
          tool_run_id: 'tr_1',
          ordinal: 1,
          tool_name: 'shell_run',
          args_json: '{"command": "echo token=[REDACTED]"}',
          approval_status: 'approved',
          approval_id: 'apr_1',
          exit_code: null,
          duration_ms: null,
          output_text: 'token=[REDACTED]',
          truncated: false,
          created_at: '2026-01-01T00:00:00Z',
        },
      ],
    }

    const fetchTrace = vi.fn(async () => sampleTrace)
    const wrapper = mount(BackgroundTaskTraceDrawer, {
      props: {
        open: true,
        taskId: 'bg_trace_1',
        fetchTrace,
      },
      global: {
        stubs: {
          USlideover: {
            props: ['open', 'title', 'description'],
            template: '<div data-testid="slideover"><slot name="body" /></div>',
          },
          UButton: {
            props: ['loading', 'color', 'variant', 'size'],
            template: '<button type="button"><slot /></button>',
          },
          UBadge: {
            template: '<span><slot /></span>',
          },
          UAlert: {
            props: ['title', 'description'],
            template: '<div role="alert">{{ title }}: {{ description }}</div>',
          },
        },
      },
    })

    await flushPromises()
    expect(fetchTrace).toHaveBeenCalledWith('bg_trace_1')
    expect(wrapper.text()).toContain('Deploy check')
    expect(wrapper.text()).toContain('echo token=[REDACTED]')
    expect(wrapper.text()).toContain('line 1')
    expect(wrapper.text()).toContain('shell_run')

    // Active task shows Cancel button in trace drawer
    const cancelBtn = wrapper.find('[data-testid="bg-trace-cancel-btn"]')
    expect(cancelBtn.exists()).toBe(true)
    await cancelBtn.trigger('click')
    expect(wrapper.emitted('cancelTask')).toEqual([['bg_trace_1']])

    wrapper.unmount()
  })
})
