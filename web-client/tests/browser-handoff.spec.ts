import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import FloatingStatusStage from '../app/components/FloatingStatusStage.vue'
import type { PendingApprovalSnapshot } from '../app/types/generated/types.gen'
import { RealtimeSession, type WebSocketLike } from '../app/utils/realtimeSession'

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

function makeHandoffApproval(
  overrides: Partial<PendingApprovalSnapshot> = {},
): PendingApprovalSnapshot {
  return {
    approval_id: 'apr_handoff_1',
    kind: 'browser_handoff',
    source: 'turn',
    turn_id: 'turn_1',
    background_task_id: null,
    background_task_title: null,
    tool_name: 'browser_request_handoff',
    action_summary: 'Complete GitHub 2FA sign-in',
    detail: 'https://github.com/login?token=%5BREDACTED%5D',
    expires_at: '2026-12-15T23:05:00Z',
    handoff_state: 'waiting',
    handoff_error: null,
    ...overrides,
  }
}

describe('Browser Handoff UI (FloatingStatusStage & ApprovalGateCard)', () => {
  it('renders Phase 1 (waiting) with reason, redacted URL, remote hint, optional error banner, and Open/Cancel actions', async () => {
    const approval = makeHandoffApproval({
      handoff_error: 'No graphical display is available on the workstation.',
    })

    const wrapper = mount(FloatingStatusStage, {
      props: {
        visible: true,
        activeTurnId: 'turn_1',
        mascotState: 'alert',
        stageText: 'Browser handoff needed',
        spriteUrl: '/mascot/alert.png',
        pendingApprovals: [approval],
        layout: 'desktop',
      },
    })

    expect(wrapper.find('[data-testid="handoff-reason"]').text()).toContain(
      'Complete GitHub 2FA sign-in',
    )
    expect(wrapper.find('[data-testid="handoff-url"]').text()).toContain(
      'https://github.com/login?token=%5BREDACTED%5D',
    )
    expect(wrapper.find('[data-testid="handoff-remote-hint"]').text()).toContain(
      'Opens on your workstation',
    )
    expect(wrapper.find('[data-testid="handoff-error-banner"]').text()).toContain(
      'No graphical display is available',
    )
    expect(wrapper.find('[data-testid="handoff-open-btn"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="handoff-cancel-btn"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="handoff-resume-btn"]').exists()).toBe(false)

    await wrapper.find('[data-testid="handoff-open-btn"]').trigger('click')
    await wrapper.find('[data-testid="handoff-cancel-btn"]').trigger('click')

    expect(wrapper.emitted('handoffAction')).toEqual([
      ['apr_handoff_1', 'open_workstation'],
      ['apr_handoff_1', 'cancel'],
    ])
  })

  it('updates in place to Phase 2 (handed_off) with Waiting status and Resume/Cancel buttons', async () => {
    const approval = makeHandoffApproval({
      handoff_state: 'handed_off',
      handoff_error: null,
      expires_at: null,
    })

    const wrapper = mount(FloatingStatusStage, {
      props: {
        visible: true,
        activeTurnId: 'turn_1',
        mascotState: 'alert',
        stageText: 'Waiting in workstation browser…',
        spriteUrl: '/mascot/alert.png',
        pendingApprovals: [approval],
        layout: 'desktop',
      },
    })

    expect(wrapper.find('[data-testid="handoff-waiting-status"]').text()).toContain(
      'Waiting in workstation browser…',
    )
    expect(wrapper.find('[data-testid="handoff-resume-btn"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="handoff-cancel-btn"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="handoff-open-btn"]').exists()).toBe(false)

    await wrapper.find('[data-testid="handoff-resume-btn"]').trigger('click')
    expect(wrapper.emitted('handoffAction')).toEqual([['apr_handoff_1', 'resume']])
  })
})

describe('RealtimeSession Browser Handoff state machine', () => {
  it('tracks waiting -> error -> handed_off -> resolved transitions and sends handoff.action', () => {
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

    activeWs!.emitServerEvent({
      type: 'approval.request',
      ...makeHandoffApproval(),
    })

    let state = session.getState().timeline
    expect(state.mascotState).toBe('alert')
    expect(state.pendingApproval?.kind).toBe('browser_handoff')
    expect(state.pendingApproval?.handoff_state).toBe('waiting')

    expect(session.sendHandoffAction('apr_handoff_1', 'open_workstation')).toBe(true)
    expect(JSON.parse(activeWs!.sent[activeWs!.sent.length - 1]!)).toEqual({
      type: 'handoff.action',
      approval_id: 'apr_handoff_1',
      action: 'open_workstation',
    })

    // Server reports display error -> stays waiting
    activeWs!.emitServerEvent({
      type: 'approval.request',
      ...makeHandoffApproval({ handoff_error: 'No display found' }),
    })
    state = session.getState().timeline
    expect(state.pendingApproval?.handoff_state).toBe('waiting')
    expect(state.pendingApproval?.handoff_error).toBe('No display found')

    // Server reports handed_off -> updates in place with expires_at=null
    activeWs!.emitServerEvent({
      type: 'approval.request',
      ...makeHandoffApproval({
        handoff_state: 'handed_off',
        handoff_error: null,
        expires_at: null,
      }),
    })
    state = session.getState().timeline
    expect(state.pendingApproval?.handoff_state).toBe('handed_off')
    expect(state.pendingApproval?.handoff_error).toBeNull()
    expect(state.pendingApproval?.expires_at).toBeNull()
    expect(state.stageText).toBe('Waiting in workstation browser…')

    // User clicks Resume -> server resolves
    expect(session.sendHandoffAction('apr_handoff_1', 'resume')).toBe(true)
    activeWs!.emitServerEvent({
      type: 'approval.resolved',
      approval_id: 'apr_handoff_1',
      decision: 'approve',
      source: 'turn',
      turn_id: 'turn_1',
    })
    state = session.getState().timeline
    expect(state.pendingApprovals).toHaveLength(0)

    session.dispose()
  })
})
