import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'
import ExtensionsSettings from '../app/components/ExtensionsSettings.vue'
import type {
  McpServerExtensionItem,
  SkillExtensionItem,
} from '../app/types/generated/types.gen'

const UButtonStub = defineComponent({
  name: 'UButton',
  props: {
    loading: { type: Boolean, default: false },
    disabled: { type: Boolean, default: false },
  },
  emits: ['click'],
  template:
    '<button type="button" :disabled="disabled || loading" @click="$emit(\'click\', $event)"><slot /></button>',
})
const UBadgeStub = defineComponent({
  name: 'UBadge',
  template: '<span><slot /></span>',
})
const UAlertStub = defineComponent({
  name: 'UAlert',
  props: { description: { type: String, default: '' } },
  template: '<div data-testid="alert">{{ description }}</div>',
})
const UCardStub = defineComponent({
  name: 'UCard',
  template: '<div><slot name="header" /><slot /></div>',
})
const USwitchStub = defineComponent({
  name: 'USwitch',
  props: {
    modelValue: { type: Boolean, default: false },
    disabled: { type: Boolean, default: false },
  },
  emits: ['update:modelValue'],
  template:
    '<button type="button" role="switch" :aria-checked="String(modelValue)" :disabled="disabled" '
    + '@click="$emit(\'update:modelValue\', !modelValue)"><slot /></button>',
})
const UInputStub = defineComponent({
  name: 'UInput',
  props: { modelValue: { type: String, default: '' } },
  emits: ['update:modelValue'],
  template: '<input :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)">',
})
const UEmptyStub = defineComponent({
  name: 'UEmpty',
  props: { title: { type: String, default: '' }, description: { type: String, default: '' } },
  template: '<div><p>{{ title }}</p><p>{{ description }}</p></div>',
})

const STUBS = {
  UButton: UButtonStub,
  UBadge: UBadgeStub,
  UAlert: UAlertStub,
  UCard: UCardStub,
  USwitch: USwitchStub,
  UInput: UInputStub,
  UEmpty: UEmptyStub,
}

const SKILLS: SkillExtensionItem[] = [
  { name: 'find-skills', description: 'Find skills.', bundled: true, disabled: false },
  { name: 'demo-skill', description: 'A demo.', bundled: false, disabled: false, source: 'acme/skills', commit: 'abcdef1234567890' },
]

const SERVERS: McpServerExtensionItem[] = [
  {
    name: 'demo-server',
    registry_name: 'io.example/demo-server',
    description: 'Demo server.',
    version: '1.0.0',
    transport: 'stdio',
    command: 'npx',
    args: ['-y', '@example/demo@1.0.0'],
    enabled: true,
    auto_approve_readonly: false,
    tool_count: 2,
    env_vars: [{ name: 'DEMO_KEY', required: true, secret_set: false }],
  },
]

function mountExtensions(overrides: Record<string, unknown> = {}) {
  const callbacks = {
    onRefresh: vi.fn(async () => {}),
    onSetSkillDisabled: vi.fn(async () => {}),
    onRemoveSkill: vi.fn(async () => {}),
    onSetMcpEnabled: vi.fn(async () => {}),
    onSetMcpAutoApprove: vi.fn(async () => {}),
    onSetMcpSecret: vi.fn(async () => {}),
    onRefreshMcpTools: vi.fn(async () => {}),
    onRemoveMcpServer: vi.fn(async () => {}),
  }
  const wrapper = mount(ExtensionsSettings, {
    props: {
      skills: SKILLS,
      mcpServers: SERVERS,
      loading: false,
      errorMessage: null,
      busyName: null,
      ...callbacks,
      ...overrides,
    },
    global: { stubs: STUBS },
  })
  return { wrapper, callbacks }
}

describe('ExtensionsSettings', () => {
  it('renders skills and MCP servers', () => {
    const { wrapper } = mountExtensions()
    expect(wrapper.find('[data-testid="skill-item-find-skills"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="skill-item-demo-skill"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="mcp-item-demo-server"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('abcdef1')
  })

  it('toggling a skill calls onSetSkillDisabled with the inverted disabled flag', async () => {
    const { wrapper, callbacks } = mountExtensions()
    await wrapper.get('[data-testid="skill-toggle-demo-skill"]').trigger('click')
    expect(callbacks.onSetSkillDisabled).toHaveBeenCalledWith('demo-skill', true)
  })

  it('bundled skills have no remove button', () => {
    const { wrapper } = mountExtensions()
    expect(wrapper.find('[data-testid="skill-remove-find-skills"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="skill-remove-demo-skill"]').exists()).toBe(true)
  })

  it('removing a skill requires two-step confirmation', async () => {
    const { wrapper, callbacks } = mountExtensions()
    await wrapper.get('[data-testid="skill-remove-demo-skill"]').trigger('click')
    expect(callbacks.onRemoveSkill).not.toHaveBeenCalled()
    expect(wrapper.get('[data-testid="skill-remove-demo-skill"]').text()).toBe('Confirm')
    await wrapper.get('[data-testid="skill-remove-demo-skill"]').trigger('click')
    expect(callbacks.onRemoveSkill).toHaveBeenCalledWith('demo-skill')
  })

  it('toggling MCP enabled and auto-approve calls the callbacks', async () => {
    const { wrapper, callbacks } = mountExtensions()
    await wrapper.get('[data-testid="mcp-toggle-demo-server"]').trigger('click')
    expect(callbacks.onSetMcpEnabled).toHaveBeenCalledWith('demo-server', false)
    await wrapper.get('[data-testid="mcp-auto-approve-demo-server"]').trigger('click')
    expect(callbacks.onSetMcpAutoApprove).toHaveBeenCalledWith('demo-server', true)
  })

  it('saving a secret submits the typed value and clears the draft', async () => {
    const { wrapper, callbacks } = mountExtensions()
    const input = wrapper.get('[data-testid="mcp-secret-input-demo-server-DEMO_KEY"]')
    await input.setValue('sk-secret')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(callbacks.onSetMcpSecret).toHaveBeenCalledWith('demo-server', 'DEMO_KEY', 'sk-secret')
    expect((input.element as HTMLInputElement).value).toBe('')
  })

  it('refresh tools and remove MCP call the callbacks (remove needs confirmation)', async () => {
    const { wrapper, callbacks } = mountExtensions()
    await wrapper.get('[data-testid="mcp-refresh-tools-demo-server"]').trigger('click')
    expect(callbacks.onRefreshMcpTools).toHaveBeenCalledWith('demo-server')
    await wrapper.get('[data-testid="mcp-remove-demo-server"]').trigger('click')
    expect(callbacks.onRemoveMcpServer).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="mcp-remove-demo-server"]').trigger('click')
    expect(callbacks.onRemoveMcpServer).toHaveBeenCalledWith('demo-server')
  })

  it('shows an error alert and empty states', () => {
    const { wrapper } = mountExtensions({
      skills: [],
      mcpServers: [],
      errorMessage: 'Something broke',
    })
    expect(wrapper.get('[data-testid="alert"]').text()).toContain('Something broke')
    expect(wrapper.text()).toContain('No skills installed yet.')
    expect(wrapper.text()).toContain('No MCP servers installed yet.')
  })
})