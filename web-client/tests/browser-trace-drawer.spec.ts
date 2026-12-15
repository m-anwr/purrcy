import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'
import BackgroundTaskTraceDrawer from '../app/components/BackgroundTaskTraceDrawer.vue'
import TurnTraceDrawer from '../app/components/TurnTraceDrawer.vue'
import type {
  BackgroundTaskTraceResponse,
  TurnTraceResponse,
} from '../app/types/generated/types.gen'
import { TimelineController } from '../app/utils/timeline'

const USlideoverStub = defineComponent({
  name: 'USlideover',
  props: {
    open: { type: Boolean, default: false },
    title: { type: String, default: '' },
    description: { type: String, default: '' },
  },
  emits: ['update:open'],
  template: `
    <div v-if="open" data-testid="trace-slideover">
      <h2>{{ title }}</h2>
      <p>{{ description }}</p>
      <slot name="body" />
    </div>
  `,
})

const UBadgeStub = defineComponent({
  name: 'UBadge',
  template: '<span data-testid="badge"><slot /></span>',
})

const UButtonStub = defineComponent({
  name: 'UButton',
  props: {
    loading: { type: Boolean, default: false },
  },
  emits: ['click'],
  template: '<button type="button" @click="$emit(\'click\', $event)"><slot /></button>',
})

const UAlertStub = defineComponent({
  name: 'UAlert',
  props: {
    title: { type: String, default: '' },
    description: { type: String, default: '' },
  },
  template: '<div data-testid="alert"><strong>{{ title }}</strong><span>{{ description }}</span></div>',
})

const BROWSER_TURN_TRACE: TurnTraceResponse = {
  turn_id: 'turn_browser_1',
  status: 'completed',
  started_at: '2026-12-15T10:00:00Z',
  completed_at: '2026-12-15T10:00:01.200Z',
  model_provider: 'openai',
  model_id: 'openai/gpt-4o',
  fallback_used: false,
  prompt_tokens: 150,
  completion_tokens: 40,
  latency_ms: 1200,
  error_code: null,
  error_message: null,
  memory_trace: null,
  tool_runs: [
    {
      tool_run_id: 'tr_browser_1',
      ordinal: 1,
      tool_name: 'browser_snapshot',
      args_json: '{}',
      approval_status: 'auto',
      approval_id: null,
      exit_code: 0,
      duration_ms: 85,
      output_text: '- Page URL: https://github.com/org/repo?token=[REDACTED]\n- Page Title: Repo',
      truncated: false,
      created_at: '2026-12-15T10:00:00.300Z',
      browser_meta: {
        redacted_url: 'https://github.com/org/repo?token=%5BREDACTED%5D',
        page_title: 'Repo · GitHub',
        action_label: 'Reading github.com…',
      },
    },
  ],
}

const BROWSER_BG_TRACE: BackgroundTaskTraceResponse = {
  task_id: 'bg_browser_1',
  kind: 'agent',
  title: 'Check GitHub repo',
  status: 'completed',
  origin_turn_id: 'turn_origin_1',
  brief_or_command: 'Inspect the open page',
  working_dir: null,
  timeout_seconds: null,
  model_used: 'openai/gpt-4o',
  progress_preview: 'Reading github.com…',
  result_summary: 'Checked repository overview.',
  output_text: 'Checked repository overview.',
  exit_code: 0,
  error_message: null,
  created_at: '2026-12-15T10:00:00Z',
  started_at: '2026-12-15T10:00:00Z',
  completed_at: '2026-12-15T10:00:02Z',
  tool_runs: [
    {
      tool_run_id: 'tr_bg_browser_1',
      ordinal: 1,
      tool_name: 'browser_find',
      args_json: '{"text": "README"}',
      approval_status: 'auto',
      approval_id: null,
      exit_code: 0,
      duration_ms: 60,
      output_text: '- link "README.md"',
      truncated: false,
      created_at: '2026-12-15T10:00:01Z',
      browser_meta: {
        redacted_url: 'https://github.com/org/repo',
        page_title: 'Repo · GitHub',
        action_label: 'Searching github.com…',
      },
    },
  ],
}

describe('Browser metadata in Turn Trace & Background Task drawers', () => {
  it('renders browser_meta subtitle collapsed and redacted URL + title expanded in TurnTraceDrawer', async () => {
    const fetchTrace = vi.fn().mockResolvedValue(BROWSER_TURN_TRACE)
    const wrapper = mount(TurnTraceDrawer, {
      props: {
        open: true,
        turnId: 'turn_browser_1',
        hostUrl: 'http://127.0.0.1:8787',
        fetchTrace,
      },
      global: {
        stubs: {
          USlideover: USlideoverStub,
          UBadge: UBadgeStub,
          UButton: UButtonStub,
          UAlert: UAlertStub,
        },
      },
    })

    await flushPromises()

    const subtitle = wrapper.find('[data-testid="tool-run-browser-subtitle"]')
    expect(subtitle.exists()).toBe(true)
    expect(subtitle.text()).toContain('Reading github.com…')

    // Expand tool run
    await wrapper.find('[data-testid="tool-run-toggle"]').trigger('click')
    const metaHeader = wrapper.find('[data-testid="tool-run-browser-meta"]')
    expect(metaHeader.exists()).toBe(true)
    expect(metaHeader.text()).toContain('Repo · GitHub')
    expect(metaHeader.text()).toContain('https://github.com/org/repo')
  })

  it('renders browser_meta subtitle collapsed and redacted URL + title expanded in BackgroundTaskTraceDrawer', async () => {
    const fetchTrace = vi.fn().mockResolvedValue(BROWSER_BG_TRACE)
    const wrapper = mount(BackgroundTaskTraceDrawer, {
      props: {
        open: true,
        taskId: 'bg_browser_1',
        hostUrl: 'http://127.0.0.1:8787',
        fetchTrace,
      },
      global: {
        stubs: {
          USlideover: USlideoverStub,
          UBadge: UBadgeStub,
          UButton: UButtonStub,
          UAlert: UAlertStub,
        },
      },
    })

    await flushPromises()

    const subtitle = wrapper.find('[data-testid="bg-tool-run-browser-subtitle"]')
    expect(subtitle.exists()).toBe(true)
    expect(subtitle.text()).toContain('Searching github.com…')

    await wrapper.find('[data-testid="bg-tool-run-toggle"]').trigger('click')
    const metaHeader = wrapper.find('[data-testid="bg-tool-run-browser-meta"]')
    expect(metaHeader.exists()).toBe(true)
    expect(metaHeader.text()).toContain('Repo · GitHub')
    expect(metaHeader.text()).toContain('https://github.com/org/repo')
  })

  it('tracks redacted browser stage label on executing MascotState without polluting Timeline', () => {
    const controller = new TimelineController()
    controller.applyServerEvent({
      type: 'status.update',
      turn_id: 'turn_browser_1',
      mascot_state: 'executing',
      stage_text: 'Reading github.com…',
    })

    const state = controller.getState()
    expect(state.mascotState).toBe('executing')
    expect(state.stageText).toBe('Reading github.com…')
    expect(state.messages).toHaveLength(0)
  })
})
