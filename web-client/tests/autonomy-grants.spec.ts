import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import ApprovalGateCard from '../app/components/ApprovalGateCard.vue'
import AutonomySettings from '../app/components/AutonomySettings.vue'
import type {
  AutonomySettingsResponse,
  PendingApprovalSnapshot,
} from '../app/types/generated/types.gen'

function approval(overrides: Partial<PendingApprovalSnapshot> = {}): PendingApprovalSnapshot {
  return {
    approval_id: 'apr_1',
    kind: 'approval',
    source: 'turn',
    turn_id: 'turn_1',
    background_task_id: null,
    background_task_title: null,
    tool_name: 'shell_run',
    action_summary: 'Run shell command: touch out.txt',
    detail: '$ touch out.txt',
    expires_at: null,
    handoff_state: null,
    handoff_error: null,
    grant_scope_label: null,
    standing_grant_label: null,
    task_grant_label: null,
    risk_badge: null,
    ...overrides,
  } as PendingApprovalSnapshot
}

describe('ApprovalGateCard grant actions', () => {
  it('shows Standing Approval and Turn Grant buttons only when labels are present', () => {
    const plain = mount(ApprovalGateCard, { props: { approval: approval() } })
    expect(plain.find('[data-testid="approval-approve-standing-btn"]').exists()).toBe(false)
    expect(plain.find('[data-testid="approval-approve-task-btn"]').exists()).toBe(false)

    const granted = mount(ApprovalGateCard, {
      props: {
        approval: approval({
          standing_grant_label: 'Always allow `touch`',
          task_grant_label: 'Allow for this task',
        }),
      },
    })
    const standing = granted.get('[data-testid="approval-approve-standing-btn"]')
    const task = granted.get('[data-testid="approval-approve-task-btn"]')
    expect(standing.text()).toBe('Always allow `touch`')
    expect(task.text()).toBe('Allow for this task')
  })

  it('emits approveStanding and approveTask with the approval id', async () => {
    const wrapper = mount(ApprovalGateCard, {
      props: {
        approval: approval({
          standing_grant_label: 'Always allow `touch`',
          task_grant_label: 'Allow for this task',
        }),
      },
    })
    await wrapper.get('[data-testid="approval-approve-standing-btn"]').trigger('click')
    await wrapper.get('[data-testid="approval-approve-task-btn"]').trigger('click')
    expect(wrapper.emitted('approveStanding')).toEqual([['apr_1']])
    expect(wrapper.emitted('approveTask')).toEqual([['apr_1']])
  })

  it('never shows grant buttons on install gates (labels absent)', () => {
    const wrapper = mount(ApprovalGateCard, {
      props: { approval: approval({ tool_name: 'skill_install' }) },
    })
    expect(wrapper.find('[data-testid="approval-approve-standing-btn"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="approval-approve-task-btn"]').exists()).toBe(false)
  })
})

const SETTINGS: AutonomySettingsResponse = {
  level: 'balanced',
  scratch_dir: '/tmp/purrcy-1000',
  builtin_safe_commands: ['ls', 'cat', 'git'],
  standing_approvals: [{ kind: 'shell_prefix', value: 'touch' }],
  config_allowlist_prefixes: ['echo'],
  updated_at: null,
}

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), { status: 200 })
}

describe('AutonomySettings', () => {
  it('loads settings, renders level options, standing approvals, and locked config rows', async () => {
    const authorizedFetch = vi.fn(async () => jsonResponse(SETTINGS))
    const wrapper = mount(AutonomySettings, {
      props: { activeHostUrl: 'http://127.0.0.1:8787', authorizedFetch },
      global: { stubs: { UButton: true, USelect: true, UInput: true } },
    })
    await vi.waitFor(() => {
      expect(wrapper.find('[data-testid="autonomy-scratch-dir"]').exists()).toBe(true)
    })
    expect(wrapper.get('[data-testid="autonomy-scratch-dir"]').text()).toBe('/tmp/purrcy-1000')
    expect(wrapper.get('[data-testid="autonomy-level-balanced"]').classes()).toContain(
      'border-primary',
    )
    expect(wrapper.get('[data-testid="standing-approvals-list"]').text()).toContain('touch')
    expect(wrapper.get('[data-testid="config-allowlist-list"]').text()).toContain('from config')
    expect(wrapper.get('[data-testid="builtin-safe-commands"]').text()).toContain('ls, cat, git')
  })

  it('switches the Autonomy Level via PUT', async () => {
    const authorizedFetch = vi.fn(async (_host: string, path: string, init?: RequestInit) => {
      if (init?.method === 'PUT') {
        return jsonResponse({ ...SETTINGS, level: 'auto' })
      }
      return jsonResponse(SETTINGS)
    })
    const wrapper = mount(AutonomySettings, {
      props: { activeHostUrl: 'http://127.0.0.1:8787', authorizedFetch },
      global: { stubs: { UButton: true, USelect: true, UInput: true } },
    })
    await vi.waitFor(() => {
      expect(wrapper.find('[data-testid="autonomy-level-auto"]').exists()).toBe(true)
    })
    await wrapper.get('[data-testid="autonomy-level-auto"]').trigger('click')
    await vi.waitFor(() => {
      expect(wrapper.get('[data-testid="autonomy-level-auto"]').classes()).toContain(
        'border-primary',
      )
    })
    const putCall = authorizedFetch.mock.calls.find((c) => c[2]?.method === 'PUT')
    expect(putCall?.[1]).toBe('/api/settings/autonomy')
    expect(JSON.parse(String(putCall?.[2]?.body))).toEqual({ level: 'auto' })
  })

  it('revokes a Standing Approval via DELETE', async () => {
    const authorizedFetch = vi.fn(async (_host: string, _path: string, init?: RequestInit) => {
      if (init?.method === 'DELETE') {
        return jsonResponse({ ...SETTINGS, standing_approvals: [] })
      }
      return jsonResponse(SETTINGS)
    })
    const wrapper = mount(AutonomySettings, {
      props: { activeHostUrl: 'http://127.0.0.1:8787', authorizedFetch },
      global: {
        stubs: {
          USelect: true,
          UInput: true,
          UButton: {
            template: '<button v-bind="$attrs" @click="$emit(\'click\')"><slot /></button>',
          },
        },
      },
    })
    await vi.waitFor(() => {
      expect(wrapper.find('[data-testid="standing-approval-revoke-touch"]').exists()).toBe(true)
    })
    await wrapper.get('[data-testid="standing-approval-revoke-touch"]').trigger('click')
    await vi.waitFor(() => {
      expect(wrapper.find('[data-testid="standing-approvals-list"]').exists()).toBe(false)
    })
    const deleteCall = authorizedFetch.mock.calls.find((c) => c[2]?.method === 'DELETE')
    expect(deleteCall?.[1]).toContain('/api/settings/autonomy/standing-approvals?')
    expect(deleteCall?.[1]).toContain('kind=shell_prefix')
    expect(deleteCall?.[1]).toContain('value=touch')
  })
})