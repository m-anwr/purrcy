import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import MessageComposer from '../app/components/MessageComposer.vue'
import CompanionView from '../app/components/CompanionView.vue'
import {
  APP_MODE_STORAGE_KEY,
  DEFAULT_APP_MODE,
  loadAppMode,
  saveAppMode,
} from '../app/utils/appMode'
import {
  companionPose,
  mascotStateLabel,
  poseForMascot,
} from '../app/utils/companionMascot'
import {
  compactDragOffset,
  expandedDragOffset,
  shouldCollapseFromSwipe,
  shouldExpandFromSwipe,
} from '../app/utils/companionSheet'

describe('app mode preference', () => {
  it('defaults to Companion Mode and persists changes', () => {
    const store = new Map<string, string>()
    const storage = {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => store.set(key, value),
    } as unknown as Storage

    expect(DEFAULT_APP_MODE).toBe('companion')
    expect(loadAppMode(storage)).toBe('companion')
    saveAppMode('chat', storage)
    expect(store.get(APP_MODE_STORAGE_KEY)).toBe('chat')
    expect(loadAppMode(storage)).toBe('chat')
    store.set(APP_MODE_STORAGE_KEY, 'nonsense')
    expect(loadAppMode(storage)).toBe('companion')
  })
})

describe('companion mascot pose mapping', () => {
  it('maps every Mascot State and idle to a pose with fallbacks', () => {
    expect(companionPose('greeting')).toBe('excited')
    expect(companionPose('thinking')).toBe('thinking')
    expect(companionPose('executing')).toBe('working')
    expect(companionPose('alert')).toBe('alert')
    expect(companionPose('completed')).toBe('success')
    expect(companionPose('idle')).toBe('working')
    expect(companionPose('dozing')).toBe('happy')
    expect(companionPose('embarrassed')).toBe('alert')
    expect(poseForMascot('thinking', true)).toBe('happy')
    expect(mascotStateLabel('thinking')).toBe('Thinking…')
    expect(mascotStateLabel('idle')).toBe('Idle')
  })
})

describe('companion swipe gestures', () => {
  it('damps drag offsets and applies thresholds', () => {
    expect(compactDragOffset(100)).toBe(0)
    expect(compactDragOffset(-10)).toBe(-4)
    expect(compactDragOffset(-200)).toBe(-36)
    expect(expandedDragOffset(-20)).toBe(0)
    expect(expandedDragOffset(100)).toBe(65)
    expect(expandedDragOffset(400)).toBe(140)
    expect(shouldExpandFromSwipe(-36)).toBe(true)
    expect(shouldExpandFromSwipe(-35)).toBe(false)
    expect(shouldCollapseFromSwipe(56)).toBe(true)
    expect(shouldCollapseFromSwipe(55)).toBe(false)
  })
})

describe('MessageComposer', () => {
  const baseProps = {
    modelValue: 'hello',
    canSend: true,
    canAttach: true,
    activeTurnId: null,
  }

  it('renders icon-only Send and Stop buttons with accessible labels', async () => {
    const wrapper = mount(MessageComposer, {
      props: baseProps,
      global: { stubs: { UIcon: true } },
    })
    expect(wrapper.find('button[aria-label="Send"]').exists()).toBe(true)
    expect(wrapper.find('button[aria-label="Stop"]').exists()).toBe(false)
    await wrapper.setProps({ activeTurnId: 'turn_1' })
    expect(wrapper.find('button[aria-label="Stop"]').exists()).toBe(true)
    expect(wrapper.find('button[aria-label="Send"]').exists()).toBe(false)
    expect(wrapper.find('button[aria-label="Add attachment"]').exists()).toBe(true)
  })

  it('emits submit on Enter and updates the draft on input', async () => {
    const wrapper = mount(MessageComposer, {
      props: baseProps,
      global: { stubs: { UIcon: true } },
    })
    const textarea = wrapper.find('textarea')
    await textarea.setValue('new prompt')
    expect(wrapper.emitted('update:modelValue')?.at(-1)).toEqual(['new prompt'])
    await textarea.trigger('keydown', { key: 'Enter' })
    expect(wrapper.emitted('submit')).toHaveLength(1)
    await textarea.trigger('keydown', { key: 'Enter', shiftKey: true })
    expect(wrapper.emitted('submit')).toHaveLength(1)
  })

  it('emits picked files and removed image keys', async () => {
    const wrapper = mount(MessageComposer, {
      props: {
        ...baseProps,
        composerImages: [{
          key: 'img-1',
          previewUrl: 'blob:preview',
          status: 'ready',
          attachmentId: 'att-1',
          error: null,
        }],
      },
      global: { stubs: { UIcon: true } },
    })
    await wrapper.find('button[aria-label="Remove attachment"]').trigger('click')
    expect(wrapper.emitted('removeImage')?.[0]).toEqual(['img-1'])
  })
})

describe('CompanionView response box', () => {
  const baseProps = {
    paired: true,
    connectionStatus: 'connected',
    isOffline: false,
    isDisconnected: false,
    missingProvider: false,
    statusText: 'Ready when you are.',
    mascotState: 'greeting' as const,
    activeTurnId: null,
  }

  function mountView(props: Record<string, unknown> = {}) {
    return mount(CompanionView, {
      props: { ...baseProps, ...props },
      global: {
        stubs: {
          UIcon: true,
          UButton: true,
          Markdown: { props: ['value'], template: '<div class="markdown-stub">{{ value }}</div>' },
          ApprovalGateCard: true,
          BackgroundTaskTray: true,
          AttachmentThumb: true,
          CompanionMascot: { template: '<div data-testid="companion-mascot-stub" />' },
        },
      },
    })
  }

  it('shows the empty greeting when there is no history', () => {
    const wrapper = mountView()
    expect(wrapper.find('[data-testid="response-empty"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="companion-status-pill"]').text()).toContain('Ready')
  })

  it('shows the caption and Read more when caption differs from content', async () => {
    const wrapper = mountView({
      messages: [{
        seq: 2,
        message_id: 'm2',
        turn_id: 't1',
        role: 'assistant',
        content: '## Full answer\n\nDetails',
        caption: 'Short caption',
        created_at: '2026-12-17T00:00:00Z',
        attachments: [],
      }],
    })
    expect(wrapper.find('[data-testid="response-caption"]').text()).toBe('Short caption')
    const readMore = wrapper.find('[data-testid="read-more-button"]')
    expect(readMore.exists()).toBe(true)

    await readMore.trigger('click')
    await nextTick()
    expect(wrapper.find('[data-testid="reading-sheet"]').exists()).toBe(true)
    expect(wrapper.find('.markdown-stub').text()).toContain('## Full answer')
    expect(wrapper.find('[data-testid="docked-cat-badge"]').exists()).toBe(true)

    await wrapper.find('[data-testid="collapse-sheet-button"]').trigger('click')
    expect(wrapper.find('[data-testid="reading-sheet"]').exists()).toBe(false)
  })

  it('falls back to full content and hides Read more when nothing is longer', () => {
    const wrapper = mountView({
      messages: [{
        seq: 2,
        message_id: 'm2',
        turn_id: null,
        role: 'assistant',
        content: 'Short reply',
        caption: null,
        created_at: '2026-12-17T00:00:00Z',
        attachments: [],
      }],
    })
    expect(wrapper.find('[data-testid="response-caption"]').text()).toBe('Short reply')
    expect(wrapper.find('[data-testid="read-more-button"]').exists()).toBe(false)
  })

  it('shows live status controls while a Turn is active and emits actions', async () => {
    const wrapper = mountView({
      statusText: 'Thinking...',
      mascotState: 'thinking',
      activeTurnId: 'turn_1',
      elapsedLabel: '3s',
      canMoveToBackground: true,
      messages: [],
    })
    expect(wrapper.find('[data-testid="response-status-text"]').text()).toBe('Thinking...')
    await wrapper.find('[data-testid="response-stop-button"]').trigger('click')
    await wrapper.find('[data-testid="move-to-background-btn"]').trigger('click')
    expect(wrapper.emitted('stop')).toHaveLength(1)
    expect(wrapper.emitted('moveToBackground')).toHaveLength(1)
  })

  const backgroundTask = {
    task_id: 'task_1',
    kind: 'shell' as const,
    title: 'Run E2E shell job',
    status: 'running' as const,
    created_at: '2026-12-17T00:00:00Z',
    started_at: '2026-12-17T00:00:00Z',
    progress_preview: 'compiling...',
  }

  it('makes the status pill tappable and toggles the tray when only background Tasks run', async () => {
    const wrapper = mountView({
      messages: [{
        seq: 2,
        message_id: 'm2',
        turn_id: null,
        role: 'assistant',
        content: 'Earlier reply',
        caption: null,
        created_at: '2026-12-17T00:00:00Z',
        attachments: [],
      }],
      activeBackgroundTasks: [backgroundTask],
    })
    const pill = wrapper.find('[data-testid="companion-status-pill"]')
    expect(pill.element.tagName).toBe('BUTTON')
    expect(wrapper.find('[data-testid="pill-background-count"]').text()).toContain('1 bg')
    await pill.trigger('click')
    await nextTick()
    expect(wrapper.findComponent({ name: 'BackgroundTaskTray' }).exists()).toBe(true)
    await pill.trigger('click')
    await nextTick()
    expect(wrapper.findComponent({ name: 'BackgroundTaskTray' }).exists()).toBe(false)
  })

  it('keeps the pill a plain label when no background Task is active', () => {
    const wrapper = mountView()
    const pill = wrapper.find('[data-testid="companion-status-pill"]')
    expect(pill.element.tagName).toBe('DIV')
    expect(wrapper.find('[data-testid="pill-background-count"]').exists()).toBe(false)
  })

  it('closes the tray when the Reading Sheet expands', async () => {
    const wrapper = mountView({
      messages: [{
        seq: 2,
        message_id: 'm2',
        turn_id: 't_old',
        role: 'assistant',
        content: '## Full answer\n\nDetails',
        caption: 'Short caption',
        created_at: '2026-12-17T00:00:00Z',
        attachments: [],
      }],
      activeBackgroundTasks: [backgroundTask],
    })
    await wrapper.find('[data-testid="companion-status-pill"]').trigger('click')
    await nextTick()
    expect(wrapper.findComponent({ name: 'BackgroundTaskTray' }).exists()).toBe(true)
    await wrapper.find('[data-testid="read-more-button"]').trigger('click')
    await nextTick()
    expect(wrapper.find('[data-testid="reading-sheet"]').exists()).toBe(true)
    expect(wrapper.findComponent({ name: 'BackgroundTaskTray' }).exists()).toBe(false)
  })

  it('shows retry and action states in the box', async () => {
    const wrapper = mountView({
      statusText: 'Disconnected',
      isDisconnected: true,
      retryAvailable: true,
      mascotState: 'embarrassed',
    })
    expect(wrapper.find('[data-testid="stage-retry-btn"]').exists()).toBe(true)
    await wrapper.find('[data-testid="stage-retry-btn"]').trigger('click')
    expect(wrapper.emitted('retry')).toHaveLength(1)

    const providerWrapper = mountView({
      statusText: 'Add an LLM provider',
      missingProvider: true,
      actionLabel: 'Configure provider',
      mascotState: 'alert',
    })
    expect(providerWrapper.find('[data-testid="stage-action-btn"]').text()).toBe('Configure provider')
    await providerWrapper.find('[data-testid="stage-action-btn"]').trigger('click')
    expect(providerWrapper.emitted('action')).toHaveLength(1)
  })

  it('shows unpaired pairing prompt instead of ask-me-anything when unpaired', () => {
    const wrapper = mountView({
      paired: false,
      connectionStatus: 'disconnected',
      messages: [],
    })
    expect(wrapper.find('[data-testid="response-unpaired"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="response-unpaired"]').text()).toContain('Connect this device')
    expect(wrapper.find('[data-testid="response-empty"]').exists()).toBe(false)
  })
})

class MockUtterance {
  text: string
  lang = ''
  rate = 1
  pitch = 1
  voice: unknown = null
  onend: ((event: Event) => void) | null = null
  onerror: ((event: Event) => void) | null = null

  constructor(text: string) {
    this.text = text
  }
}

describe('CompanionView speech controls', () => {
  const baseProps = {
    paired: true,
    connectionStatus: 'connected',
    isOffline: false,
    isDisconnected: false,
    missingProvider: false,
    statusText: 'Ready when you are.',
    mascotState: 'greeting' as const,
    activeTurnId: null,
  }

  const assistantReply = {
    seq: 2,
    message_id: 'm2',
    turn_id: 't1',
    role: 'assistant' as const,
    content: '## Full answer\n\nDetails',
    caption: 'Short caption',
    created_at: '2026-12-17T00:00:00Z',
    attachments: [],
  }

  let speakMock: ReturnType<typeof vi.fn>
  let cancelMock: ReturnType<typeof vi.fn>

  function installSpeech() {
    speakMock = vi.fn()
    cancelMock = vi.fn()
    Object.defineProperty(window, 'speechSynthesis', {
      configurable: true,
      writable: true,
      value: {
        getVoices: vi.fn(() => []),
        speak: speakMock,
        cancel: cancelMock,
        pause: vi.fn(),
        resume: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        speaking: false,
        pending: false,
        paused: false,
      },
    })
    vi.stubGlobal('SpeechSynthesisUtterance', MockUtterance)
  }

  beforeEach(() => {
    localStorage.clear()
    installSpeech()
  })

  afterEach(() => {
    Reflect.deleteProperty(window, 'speechSynthesis')
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  function mountView(props: Record<string, unknown> = {}) {
    return mount(CompanionView, {
      props: { ...baseProps, ...props },
      global: {
        stubs: {
          UIcon: true,
          UButton: true,
          Markdown: { props: ['value'], template: '<div class="markdown-stub">{{ value }}</div>' },
          ApprovalGateCard: true,
          BackgroundTaskTray: true,
          AttachmentThumb: true,
          CompanionMascot: { template: '<div data-testid="companion-mascot-stub" />' },
        },
      },
    })
  }

  it('renders the speak button in the caption row when speech is supported', () => {
    const wrapper = mountView({
      messages: [{ ...assistantReply, caption: null, content: 'Short reply' }],
    })
    expect(wrapper.find('[data-testid="read-more-button"]').exists()).toBe(false)
    const speakButton = wrapper.find('[data-testid="companion-speak-btn"]')
    expect(speakButton.exists()).toBe(true)
    expect(speakButton.text()).toContain('Speak')
    expect(speakButton.attributes('aria-label')).toBe('Speak this reply')
    expect(speakButton.attributes('aria-pressed')).toBe('false')
    wrapper.unmount()
  })

  it('renders the speak button beside Inspect trace inside the reading sheet', async () => {
    const wrapper = mountView({
      messages: [assistantReply],
      inspectableAssistantSeqs: new Set([2]),
    })
    await wrapper.find('[data-testid="read-more-button"]').trigger('click')
    await nextTick()
    const sheet = wrapper.find('[data-testid="reading-sheet"]')
    expect(sheet.exists()).toBe(true)
    expect(sheet.find('[data-testid="companion-inspect-trace"]').exists()).toBe(true)
    expect(sheet.find('[data-testid="companion-sheet-speak-btn"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('toggles the label from Speak to Stop and speaks the full reply content', async () => {
    const wrapper = mountView({ messages: [assistantReply] })
    const speakButton = wrapper.find('[data-testid="companion-speak-btn"]')
    expect(speakButton.text()).toContain('Speak')

    await speakButton.trigger('click')
    await nextTick()

    expect(speakButton.text()).toContain('Stop')
    expect(speakButton.attributes('aria-label')).toBe('Stop speaking this reply')
    expect(speakButton.attributes('aria-pressed')).toBe('true')
    expect(speakMock).toHaveBeenCalled()
    const spoken = speakMock.mock.calls
      .map(call => (call[0] as MockUtterance).text)
      .join(' ')
    expect(spoken).toContain('Full answer')
    expect(spoken).toContain('Details')
    expect(spoken).not.toContain('Short caption')
    wrapper.unmount()
  })

  it('calls speechSynthesis.cancel() when the Stop button is pressed', async () => {
    const wrapper = mountView({ messages: [assistantReply] })
    const speakButton = wrapper.find('[data-testid="companion-speak-btn"]')

    await speakButton.trigger('click')
    await nextTick()
    expect(speakButton.text()).toContain('Stop')

    await speakButton.trigger('click')
    await nextTick()

    expect(cancelMock).toHaveBeenCalled()
    expect(speakButton.text()).toContain('Speak')
    expect(speakButton.attributes('aria-pressed')).toBe('false')
    wrapper.unmount()
  })

  it('hides speak buttons in both rows when speech is unsupported', async () => {
    Reflect.deleteProperty(window, 'speechSynthesis')
    const wrapper = mountView({
      messages: [assistantReply],
      inspectableAssistantSeqs: new Set([2]),
    })
    expect(wrapper.find('[data-testid="companion-speak-btn"]').exists()).toBe(false)

    await wrapper.find('[data-testid="read-more-button"]').trigger('click')
    await nextTick()
    expect(wrapper.find('[data-testid="reading-sheet"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="companion-inspect-trace"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="companion-sheet-speak-btn"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
