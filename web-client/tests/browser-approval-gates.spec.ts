import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ApprovalGateCard from '../app/components/ApprovalGateCard.vue'
import FloatingStatusStage from '../app/components/FloatingStatusStage.vue'
import { TimelineController } from '../app/utils/timeline'
import { RealtimeSession } from '../app/utils/realtimeSession'
import type { PendingApprovalSnapshot } from '../app/types/generated/types.gen'

describe('Browser Approval Gate cards (2-button vs 3-button and risk badge)', () => {
  it('renders 3-button card with site-grant button and emits approveSiteTask', async () => {
    const approval: PendingApprovalSnapshot = {
      approval_id: 'apr_ui_1',
      source: 'turn',
      turn_id: 'turn_1',
      tool_name: 'browser_type',
      action_summary: 'Type into app.example.com',
      detail: 'origin: https://app.example.com\ntarget: textbox "Password" [ref=e5]\ntext: [REDACTED]',
      grant_scope_label: 'Approve on app.example.com (this task)',
      risk_badge: null,
    }

    const wrapper = mount(ApprovalGateCard, {
      props: { approval, showSummary: true },
    })

    expect(wrapper.find('[data-testid="approval-risk-badge"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="approval-reject-btn"]').text()).toBe('Reject')
    expect(wrapper.find('[data-testid="approval-approve-btn"]').text()).toBe('Approve once')
    const siteBtn = wrapper.find('[data-testid="approval-approve-site-btn"]')
    expect(siteBtn.exists()).toBe(true)
    expect(siteBtn.text()).toBe('Approve on app.example.com (this task)')

    await siteBtn.trigger('click')
    expect(wrapper.emitted('approveSiteTask')).toEqual([['apr_ui_1']])
  })

  it('renders 2-button card with High risk badge and no site-grant button', async () => {
    const approval: PendingApprovalSnapshot = {
      approval_id: 'apr_eval_1',
      source: 'turn',
      turn_id: 'turn_1',
      tool_name: 'browser_evaluate',
      action_summary: 'Run JavaScript on app.example.com',
      detail: 'origin: https://app.example.com\n---\n() => document.title',
      grant_scope_label: null,
      risk_badge: 'High risk',
    }

    const wrapper = mount(FloatingStatusStage, {
      props: {
        layout: 'pill',
        visible: true,
        mascotState: 'alert',
        stageText: 'Needs your approval',
        spriteUrl: '/mascot/alert.png',
        activeTurnId: 'turn_1',
        pendingApprovals: [approval],
      },
    })

    const badge = wrapper.find('[data-testid="approval-risk-badge"]')
    expect(badge.exists()).toBe(true)
    expect(badge.text()).toContain('High risk')
    expect(wrapper.find('[data-testid="approval-approve-site-btn"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="approval-approve-btn"]').text()).toBe('Approve')
    expect(wrapper.find('[data-testid="approval-reject-btn"]').text()).toBe('Reject')
  })

  it('forwards approveSiteTask through FloatingStatusStage across layouts', async () => {
    const approval: PendingApprovalSnapshot = {
      approval_id: 'apr_click_1',
      source: 'turn',
      turn_id: 'turn_1',
      tool_name: 'browser_click',
      action_summary: 'Click app.example.com',
      detail: 'target: button "Submit" [ref=e6]',
      grant_scope_label: 'Approve on app.example.com (this task)',
      risk_badge: null,
    }

    const wrapper = mount(FloatingStatusStage, {
      props: {
        layout: 'center',
        visible: true,
        mascotState: 'alert',
        stageText: 'Needs your approval',
        spriteUrl: '/mascot/alert.png',
        activeTurnId: 'turn_1',
        pendingApprovals: [approval],
      },
    })

    await wrapper.find('[data-testid="approval-approve-site-btn"]').trigger('click')
    expect(wrapper.emitted('approveSiteTask')).toEqual([['apr_click_1']])
  })

  it('preserves grant_scope_label and risk_badge in TimelineController and sends approve_site_task over WS', () => {
    const ctrl = new TimelineController()
    ctrl.applyServerEvent({
      type: 'approval.request',
      approval_id: 'apr_1',
      source: 'turn',
      turn_id: 'turn_1',
      tool_name: 'browser_click',
      action_summary: 'Click app.example.com',
      detail: 'target: button "Go" [ref=e1]',
      grant_scope_label: 'Approve on app.example.com (this task)',
      risk_badge: 'Web-tainted',
    })

    const pending = ctrl.getState().pendingApprovals[0]
    expect(pending?.grant_scope_label).toBe('Approve on app.example.com (this task)')
    expect(pending?.risk_badge).toBe('Web-tainted')

    const sentPayloads: string[] = []
    let fakeWsInstance: FakeWS | null = null
    class FakeWS {
      static readonly OPEN = 1
      readyState = 1
      onopen: (() => void) | null = null
      onmessage: ((ev: { data: string }) => void) | null = null
      onclose: ((ev: { code: number; reason: string }) => void) | null = null
      onerror: (() => void) | null = null
      constructor() {
        // eslint-disable-next-line @typescript-eslint/no-this-alias
        fakeWsInstance = this
      }
      send(data: string) {
        sentPayloads.push(data)
      }
      close() {}
    }

    const session = new RealtimeSession({
      getHostUrl: () => 'http://localhost:8787',
      getAccessToken: () => 'tok',
      refreshAccessToken: async () => false,
      authorizedFetch: async () => new Response('{}'),
      onStateChange: () => {},
      createWebSocket: () => new FakeWS() as unknown as WebSocket,
    })
    session.connect()
    fakeWsInstance?.onopen?.()
    fakeWsInstance?.onmessage?.({
      data: JSON.stringify({
        type: 'session.snapshot',
        latest_seq: 0,
        pending_approvals: [],
        active_background_tasks: [],
      }),
    })
    const ok = session.respondApproval('apr_1', 'approve_site_task')
    expect(ok).toBe(true)
    expect(sentPayloads.some((p) => p.includes('"decision":"approve_site_task"'))).toBe(true)
    session.dispose()
  })
})
