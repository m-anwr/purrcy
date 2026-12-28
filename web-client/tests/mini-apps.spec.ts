import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import type { MiniAppCardItem, MiniAppRecord, MiniAppSummary } from '../app/types/generated/types.gen'
import { MINI_APP_CSP, buildSandboxedMiniAppHtml } from '../app/utils/miniAppSandbox'
import MiniAppsDrawer from '../app/components/MiniAppsDrawer.vue'
import MiniAppViewer from '../app/components/MiniAppViewer.vue'
import TimelineBubble from '../app/components/TimelineBubble.vue'

function makeSummary(overrides: Partial<MiniAppSummary> = {}): MiniAppSummary {
  return {
    id: 'app_123456789abc',
    title: 'Tokyo Packing List',
    description: 'Interactive travel checklist',
    icon: 'plane',
    pinned: true,
    version: 2,
    has_previous_version: true,
    created_at: '2026-12-24T10:00:00+00:00',
    updated_at: '2026-12-24T12:00:00+00:00',
    ...overrides,
  }
}

function makeRecord(overrides: Partial<MiniAppRecord> = {}): MiniAppRecord {
  return {
    ...makeSummary(),
    html: '<html><head><title>Test</title></head><body><h1>Packing</h1></body></html>',
    state: { items: ['Passport'] },
    ...overrides,
  }
}

const uiStubs = {
  UIcon: { template: '<span />' },
  UButton: {
    props: ['disabled', 'type'],
    template: '<button :type="type || \'button\'" :disabled="disabled"><slot /></button>',
  },
  USlideover: {
    props: ['open', 'title'],
    template: '<div v-if="open" data-testid="slideover"><slot name="body" /></div>',
  },
  Markdown: {
    props: ['value'],
    template: '<div>{{ value }}</div>',
  },
  AttachmentThumb: { template: '<div />' },
  AttachmentFileCard: { template: '<div />' },
}

describe('miniAppSandbox', () => {
  it('injects strict CSP and window.purrcy bridge while escaping script tags in state', () => {
    const html = buildSandboxedMiniAppHtml(
      '<html><head></head><body>Hello</body></html>',
      'tok_123',
      { evil: '</script><script>alert(1)</script>' },
    )
    expect(html).toContain(MINI_APP_CSP)
    expect(html).toContain('window.purrcy=')
    expect(html).not.toContain('</script><script>alert(1)')
    expect(html).toContain('\\u003c/script\\u003e')
  })
})

describe('MiniAppsDrawer', () => {
  it('separates pinned and recent apps and emits open, pin, edit, and delete', async () => {
    const pinned = makeSummary({ id: 'app_pinned', title: 'Pinned Calc', pinned: true })
    const recent = makeSummary({ id: 'app_recent', title: 'Recent Notes', pinned: false })

    const wrapper = mount(MiniAppsDrawer, {
      props: { open: true, pinnedApps: [pinned], unpinnedApps: [recent] },
      global: { stubs: uiStubs },
    })

    expect(wrapper.find('[data-testid="mini-apps-section-pinned"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="mini-apps-section-recent"]').exists()).toBe(true)

    await wrapper.get('[data-testid="mini-app-open-app_pinned"]').trigger('click')
    await wrapper.get('[data-testid="mini-app-unpin-app_pinned"]').trigger('click')
    await wrapper.get('[data-testid="mini-app-pin-app_recent"]').trigger('click')
    await wrapper.get('[data-testid="mini-app-edit-chat-app_pinned"]').trigger('click')

    expect(wrapper.emitted('openApp')?.[0]).toEqual(['app_pinned'])
    expect(wrapper.emitted('togglePin')?.[0]).toEqual(['app_pinned', false])
    expect(wrapper.emitted('togglePin')?.[1]).toEqual(['app_recent', true])
    expect(wrapper.emitted('editWithPurrcy')?.[0]).toEqual([pinned])
  })
})

describe('MiniAppViewer', () => {
  it('renders strict sandbox="allow-scripts" iframe and emits undo, pin, edit, close', async () => {
    const app = makeRecord()
    const wrapper = mount(MiniAppViewer, {
      props: { app, mode: 'split' },
      global: { stubs: uiStubs },
    })

    const iframe = wrapper.get('[data-testid="mini-app-iframe"]')
    expect(iframe.attributes('sandbox')).toBe('allow-scripts')
    expect(iframe.attributes('srcdoc')).toContain(MINI_APP_CSP)

    await wrapper.get('[data-testid="mini-app-viewer-undo"]').trigger('click')
    await wrapper.get('[data-testid="mini-app-viewer-pin"]').trigger('click')
    await wrapper.get('[data-testid="mini-app-viewer-edit"]').trigger('click')
    await wrapper.get('[data-testid="mini-app-viewer-close"]').trigger('click')

    expect(wrapper.emitted('undo')?.[0]).toEqual([app.id])
    expect(wrapper.emitted('togglePin')?.[0]).toEqual([app.id, false])
    expect(wrapper.emitted('editWithPurrcy')?.[0]).toEqual([app])
    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  it('does NOT rebuild iframe srcdoc when only state or metadata changes', async () => {
    const app = makeRecord({ state: { value: '12' } })
    const wrapper = mount(MiniAppViewer, {
      props: { app, mode: 'split' },
      global: { stubs: uiStubs },
    })

    const iframe = wrapper.get('[data-testid="mini-app-iframe"]')
    const initialSrcdoc = iframe.attributes('srcdoc')

    // Simulate saveState / togglePin replacing the app object with identical id & html
    await wrapper.setProps({
      app: { ...app, state: { value: '123' }, pinned: !app.pinned },
    })
    expect(iframe.attributes('srcdoc')).toBe(initialSrcdoc)

    // Changing html DOES rebuild srcdoc
    await wrapper.setProps({
      app: { ...app, html: '<html><body><h1>v3</h1></body></html>' },
    })
    expect(iframe.attributes('srcdoc')).not.toBe(initialSrcdoc)
  })
})

describe('TimelineBubble inline Mini-App cards', () => {
  it('renders clickable Mini-App card and emits openMiniApp', async () => {
    const cards: MiniAppCardItem[] = [
      {
        app_id: 'app_tip1',
        title: 'Tip Calculator',
        description: 'Split bills',
        icon: 'calculator',
        action: 'created',
        pinned: true,
        version: 1,
      },
    ]

    const wrapper = mount(TimelineBubble, {
      props: {
        role: 'assistant',
        content: 'Here is your calculator!',
        createdAt: '2026-12-24T12:00:00+00:00',
        miniAppCards: cards,
      },
      global: { stubs: uiStubs },
    })

    await wrapper.get('[data-testid="mini-app-card-open"]').trigger('click')
    expect(wrapper.emitted('openMiniApp')?.[0]).toEqual(['app_tip1'])
  })

  it('builds standalone downloadable HTML and triggers download from MiniAppViewer', async () => {
    const { buildStandaloneMiniAppHtml, miniAppDownloadFilename } = await import(
      '../app/utils/miniAppSandbox'
    )
    expect(miniAppDownloadFilename('German G1 Exam Trainer!')).toBe('german-g1-exam-trainer.html')
    expect(miniAppDownloadFilename('   ')).toBe('mini-app.html')

    const standalone = buildStandaloneMiniAppHtml(
      '<html><head><title>Quiz</title></head><body>Hi</body></html>',
      'app_quiz',
      { streak: 4 },
    )
    expect(standalone).toContain('window.purrcy=')
    expect(standalone).toContain('localStorage')
    expect(standalone).toContain('"streak":4')
    expect(standalone).not.toContain('Content-Security-Policy')

    const createObjectURL = vi.fn(() => 'blob:mock-url')
    const revokeObjectURL = vi.fn()
    const origCreate = URL.createObjectURL
    const origRevoke = URL.revokeObjectURL
    URL.createObjectURL = createObjectURL
    URL.revokeObjectURL = revokeObjectURL
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    try {
      const wrapper = mount(MiniAppViewer, {
        props: {
          app: {
            id: 'app_quiz',
            title: 'German G1 Exam Trainer',
            description: 'Practice words',
            icon: 'sparkles',
            html: '<html><body>Hi</body></html>',
            state: { streak: 4 },
            pinned: false,
            version: 1,
            has_previous_version: false,
            created_at: '2026-12-27T00:00:00Z',
            updated_at: '2026-12-27T00:00:00Z',
          },
        },
        global: { stubs: uiStubs },
      })
      await wrapper.get('[data-testid="mini-app-viewer-download"]').trigger('click')
      expect(createObjectURL).toHaveBeenCalledTimes(1)
      expect(clickSpy).toHaveBeenCalledTimes(1)
      wrapper.unmount()
    } finally {
      clickSpy.mockRestore()
      URL.createObjectURL = origCreate
      URL.revokeObjectURL = origRevoke
    }
  })
})
