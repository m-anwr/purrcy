import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'
import TimelineBubble from '../app/components/TimelineBubble.vue'
import TurnTraceDrawer from '../app/components/TurnTraceDrawer.vue'
import type { TurnTraceResponse } from '../app/types/generated/types.gen'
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

const SAMPLE_TRACE: TurnTraceResponse = {
  turn_id: 'turn_abc123',
  status: 'completed',
  started_at: '2026-12-14T14:00:00Z',
  completed_at: '2026-12-14T14:00:01.420Z',
  model_provider: 'anthropic',
  model_id: 'anthropic/claude-3-5-sonnet',
  fallback_used: true,
  prompt_tokens: 320,
  completion_tokens: 85,
  latency_ms: 1420,
  error_code: null,
  error_message: null,
  memory_trace: null,
  tool_runs: [
    {
      tool_run_id: 'tr_1',
      ordinal: 1,
      tool_name: 'file_read',
      args_json: '{"path": "README.md"}',
      approval_status: 'auto',
      approval_id: null,
      exit_code: 0,
      duration_ms: 14,
      output_text: '1: # Purrcy\n2: API_KEY=[REDACTED]',
      truncated: false,
      created_at: '2026-12-14T14:00:00.200Z',
    },
    {
      tool_run_id: 'tr_2',
      ordinal: 2,
      tool_name: 'shell_run',
      args_json: '{"command": "ls -la"}',
      approval_status: 'approved',
      approval_id: 'apr_9',
      exit_code: 0,
      duration_ms: 42,
      output_text: 'total 12\nREADME.md',
      truncated: true,
      created_at: '2026-12-14T14:00:00.500Z',
    },
  ],
}

describe('Turn Trace Timeline integration & debug drawer', () => {
  it('propagates turn_id on live timeline.message WebSocket events', () => {
    const controller = new TimelineController()
    controller.applyServerEvent({
      type: 'timeline.message',
      seq: 7,
      message_id: 'msg_7',
      turn_id: 'turn_live_7',
      role: 'assistant',
      content: 'All checked!',
      created_at: '2026-12-14T14:00:01Z',
    })

    const state = controller.getState()
    expect(state.messages).toHaveLength(1)
    expect(state.messages[0]?.turn_id).toBe('turn_live_7')
  })

  it('keeps assistant bubbles clean at rest and reveals Inspect trace on tap/hover', async () => {
    const assistantWrapper = mount(TimelineBubble, {
      props: {
        role: 'assistant',
        content: 'Here is the summary.',
        createdAt: '2026-12-14T14:00:01Z',
        turnId: 'turn_abc123',
      },
    })

    const inspectBtn = assistantWrapper.find('[data-testid="inspect-trace-btn"]')
    expect(inspectBtn.exists()).toBe(true)
    expect(inspectBtn.text()).toContain('Inspect trace')
    // Visually hidden at rest until hover/focus/tap
    expect(inspectBtn.classes()).toContain('opacity-0')

    // Mobile tap on bubble reveals the action
    await assistantWrapper.find('[data-testid="timeline-bubble-card"]').trigger('click')
    expect(inspectBtn.classes()).toContain('opacity-100')

    await inspectBtn.trigger('click')
    expect(assistantWrapper.emitted('inspectTrace')).toEqual([['turn_abc123']])

    // User bubble never shows Inspect trace
    const userWrapper = mount(TimelineBubble, {
      props: {
        role: 'user',
        content: 'Check my repo',
        createdAt: '2026-12-14T14:00:00Z',
        turnId: 'turn_abc123',
      },
    })
    expect(userWrapper.find('[data-testid="inspect-trace-btn"]').exists()).toBe(false)
  })

  it('renders provider/model, fallback badge, tokens, latency, and collapsible Tool Runs in TurnTraceDrawer', async () => {
    const fetchTrace = vi.fn().mockResolvedValue(SAMPLE_TRACE)

    const wrapper = mount(TurnTraceDrawer, {
      props: {
        open: true,
        turnId: 'turn_abc123',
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
    expect(fetchTrace).toHaveBeenCalledWith('turn_abc123')

    const text = wrapper.text()
    expect(text).toContain('anthropic/claude-3-5-sonnet')
    expect(text).toContain('anthropic')
    expect(text).toContain('Fallback')
    expect(text).toContain('320')
    expect(text).toContain('85')
    expect(text).toContain('405')
    expect(text).toContain('1.42s')

    // Tool Runs are listed and collapsed by default
    const toolToggles = wrapper.findAll('[data-testid="tool-run-toggle"]')
    expect(toolToggles).toHaveLength(2)
    expect(wrapper.find('[data-testid="tool-run-details"]').exists()).toBe(false)

    // Expanding first tool run shows sanitized args and output
    await toolToggles[0]!.trigger('click')
    const details = wrapper.find('[data-testid="tool-run-details"]')
    expect(details.exists()).toBe(true)
    expect(details.text()).toContain('README.md')
    expect(details.text()).toContain('API_KEY=[REDACTED]')

    // Expanding second tool run shows truncated badge and approved status
    await toolToggles[1]!.trigger('click')
    expect(wrapper.text()).toContain('approved')
    expect(wrapper.text()).toContain('Truncated')
  })

  it('shows Inspect trace only on the final assistant bubble of a completed multi-bubble Turn', async () => {
    const { getInspectableAssistantSeqs } = await import('../app/utils/timeline')
    const controller = new TimelineController()
    controller.applyServerEvent({
      type: 'timeline.message',
      seq: 1,
      message_id: 'm_u1',
      turn_id: 'turn_split',
      role: 'user',
      content: 'Launch timer',
      created_at: '2026-12-15T12:41:00Z',
      client_msg_id: 'c_1',
    })
    controller.applyServerEvent({
      type: 'token.delta',
      turn_id: 'turn_split',
      delta: 'Launching now.',
    })
    controller.applyServerEvent({
      type: 'timeline.message',
      seq: 2,
      message_id: 'm_a1',
      turn_id: 'turn_split',
      role: 'assistant',
      content: 'Launching now.',
      created_at: '2026-12-15T12:41:01Z',
      is_final: false,
    })

    // While turn_split is still active, neither bubble is inspectable yet
    const midState = controller.getState()
    expect(
      getInspectableAssistantSeqs(midState.messages, midState.activeTurnId).has(2),
    ).toBe(false)

    // Once the final bubble arrives, only seq 3 (the final assistant bubble) is inspectable
    controller.applyServerEvent({
      type: 'timeline.message',
      seq: 3,
      message_id: 'm_a2',
      turn_id: 'turn_split',
      role: 'assistant',
      content: 'Approval expired.',
      created_at: '2026-12-15T12:47:00Z',
      is_final: true,
    })

    const finalState = controller.getState()
    const inspectable = getInspectableAssistantSeqs(finalState.messages, finalState.activeTurnId)
    expect(inspectable.has(2)).toBe(false)
    expect(inspectable.has(3)).toBe(true)

    const preBubble = mount(TimelineBubble, {
      props: {
        role: 'assistant',
        content: 'Launching now.',
        createdAt: '2026-12-15T12:41:01Z',
        turnId: 'turn_split',
        showInspectTrace: inspectable.has(2),
      },
    })
    expect(preBubble.find('[data-testid="inspect-trace-btn"]').exists()).toBe(false)

    const postBubble = mount(TimelineBubble, {
      props: {
        role: 'assistant',
        content: 'Approval expired.',
        createdAt: '2026-12-15T12:47:00Z',
        turnId: 'turn_split',
        showInspectTrace: inspectable.has(3),
      },
    })
    expect(postBubble.find('[data-testid="inspect-trace-btn"]').exists()).toBe(true)
  })
})
