import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import FloatingStatusStage from '../app/components/FloatingStatusStage.vue'
import TimelineBubble from '../app/components/TimelineBubble.vue'
import type { MascotState } from '../app/types/generated/types.gen'
import { MASCOT_POOLS, MascotFramePicker } from '../app/utils/mascot'
import { loadStageLayout, saveStageLayout, type StageLayout } from '../app/utils/stageLayout'
import { COMPLETED_DISMISS_MS, DOZING_IDLE_MS, TimelineController } from '../app/utils/timeline'

class MemoryStorage implements Storage {
  private store = new Map<string, string>()
  get length(): number {
    return this.store.size
  }
  clear(): void {
    this.store.clear()
  }
  getItem(key: string): string | null {
    return this.store.get(key) ?? null
  }
  key(index: number): string | null {
    return Array.from(this.store.keys())[index] ?? null
  }
  removeItem(key: string): void {
    this.store.delete(key)
  }
  setItem(key: string, value: string): void {
    this.store.set(key, value)
  }
}

afterEach(() => {
  vi.useRealTimers()
})

describe('MascotFramePicker', () => {
  it('covers all 7 Mascot States and avoids repeating frames consecutively across Turns', () => {
    const allStates: MascotState[] = [
      'greeting',
      'thinking',
      'executing',
      'alert',
      'completed',
      'dozing',
      'embarrassed',
    ]
    const picker = new MascotFramePicker()

    for (const state of allStates) {
      const pool = MASCOT_POOLS[state]
      expect(pool.length).toBeGreaterThanOrEqual(2)

      const first = picker.pick(state)
      const second = picker.pick(state)
      expect(pool).toContain(first)
      expect(pool).toContain(second)
      expect(second).not.toBe(first)
    }
  })
})

describe('TimelineController', () => {
  it('deduplicates and orders Timeline messages strictly by monotonic seq', () => {
    const controller = new TimelineController()

    controller.mergeHistory([
      {
        seq: 3,
        message_id: 'm3',
        role: 'user',
        content: 'Third',
        created_at: '2026-12-14T00:00:03Z',
      },
      {
        seq: 1,
        message_id: 'm1',
        role: 'user',
        content: 'First',
        created_at: '2026-12-14T00:00:01Z',
      },
    ])

    controller.applyServerEvent({
      type: 'timeline.message',
      seq: 2,
      message_id: 'm2',
      role: 'assistant',
      content: 'Second',
      created_at: '2026-12-14T00:00:02Z',
    })
    // Duplicate seq=2 frame arrives
    controller.applyServerEvent({
      type: 'timeline.message',
      seq: 2,
      message_id: 'm2',
      role: 'assistant',
      content: 'Second',
      created_at: '2026-12-14T00:00:02Z',
    })

    const snap = controller.getState()
    expect(snap.messages.map((m) => m.seq)).toEqual([1, 2, 3])
    expect(snap.latestSeq).toBe(3)
  })

  it('transitions to Completed ("All done!") for 1.2s on first token.delta then dismisses', () => {
    vi.useFakeTimers()
    const controller = new TimelineController()

    controller.applyServerEvent({
      type: 'status.update',
      turn_id: 'turn_1',
      mascot_state: 'thinking',
      stage_text: 'Thinking...',
      started_at: '2026-12-14T00:00:00Z',
    })
    expect(controller.getState().stageVisible).toBe(true)
    expect(controller.getState().mascotState).toBe('thinking')

    // First token.delta triggers Completed ("All done!")
    controller.applyServerEvent({
      type: 'token.delta',
      turn_id: 'turn_1',
      delta: 'Hello ',
    })
    expect(controller.getState().mascotState).toBe('completed')
    expect(controller.getState().stageText).toBe('All done!')
    expect(controller.getState().stageVisible).toBe(true)
    expect(controller.getState().streamingText).toBe('Hello ')

    // Second token.delta appends text without resetting the 1.2s timer
    vi.advanceTimersByTime(600)
    controller.applyServerEvent({
      type: 'token.delta',
      turn_id: 'turn_1',
      delta: 'world!',
    })
    expect(controller.getState().stageVisible).toBe(true)
    expect(controller.getState().streamingText).toBe('Hello world!')

    // At 1199ms still visible; at 1200ms dismissed
    vi.advanceTimersByTime(COMPLETED_DISMISS_MS - 601)
    expect(controller.getState().stageVisible).toBe(true)
    vi.advanceTimersByTime(1)
    expect(controller.getState().stageVisible).toBe(false)

    controller.dispose()
  })

  it('transitions locally to Dozing and auto-hides after 5 minutes of inactivity', () => {
    vi.useFakeTimers()
    const controller = new TimelineController()

    controller.applyServerEvent({
      type: 'session.snapshot',
      latest_seq: 0,
    })
    expect(controller.getState().mascotState).toBe('greeting')
    expect(controller.getState().stageVisible).toBe(true)

    vi.advanceTimersByTime(DOZING_IDLE_MS - 1)
    expect(controller.getState().mascotState).toBe('greeting')

    vi.advanceTimersByTime(1)
    expect(controller.getState().mascotState).toBe('dozing')
    expect(controller.getState().stageVisible).toBe(false)

    controller.dispose()
  })

  it('preserves active Turn stage on turn_in_progress error and does not advance latestSeq on session.snapshot alone', () => {
    const controller = new TimelineController()

    controller.applyServerEvent({
      type: 'session.snapshot',
      latest_seq: 5,
    })
    // latestSeq stays 0 until messages are actually merged so failed history replay can retry
    expect(controller.getState().latestSeq).toBe(0)

    controller.applyServerEvent({
      type: 'status.update',
      turn_id: 'turn_live',
      mascot_state: 'thinking',
      stage_text: 'Thinking...',
      started_at: '2026-12-14T00:00:00Z',
    })
    controller.applyServerEvent({
      type: 'turn.error',
      turn_id: 'turn_live',
      code: 'turn_in_progress',
      message: 'Another Turn is currently running.',
      retryable: true,
    })

    const snap = controller.getState()
    expect(snap.activeTurnId).toBe('turn_live')
    expect(snap.mascotState).toBe('thinking')
    expect(snap.stageText).toBe('Thinking...')
    expect(snap.stageVisible).toBe(true)
    expect(snap.lastError?.code).toBe('turn_in_progress')

    controller.dispose()
  })
})

describe('Stage layout persistence and FloatingStatusStage layouts', () => {
  it('defaults to Peeking Center Stage ("center") and persists per-device layout in localStorage', () => {
    const storage = new MemoryStorage()
    expect(loadStageLayout(storage)).toBe('center')

    saveStageLayout('dock', storage)
    expect(loadStageLayout(storage)).toBe('dock')

    saveStageLayout('pill', storage)
    expect(loadStageLayout(storage)).toBe('pill')
  })

  it.each<StageLayout>(['center', 'dock', 'pill'])(
    'renders FloatingStatusStage in %s layout with mascot artwork and cancel action',
    (layout) => {
      const wrapper = mount(FloatingStatusStage, {
        props: {
          layout,
          visible: true,
          mascotState: 'thinking',
          stageText: 'Thinking...',
          spriteUrl: '/mascot/thinking.webp',
          activeTurnId: 'turn_abc',
          elapsedLabel: '2s',
        },
      })

      expect(wrapper.find(`[data-stage-layout="${layout}"]`).exists()).toBe(true)
      const img = wrapper.find('img')
      expect(img.exists()).toBe(true)
      expect(img.attributes('src')).toBe('/mascot/thinking.webp')
      expect(wrapper.text()).toContain('Thinking...')

      if (layout === 'pill') {
        expect(Number(img.attributes('width'))).toBeGreaterThanOrEqual(80)
        expect(Number(img.attributes('width'))).toBeLessThanOrEqual(84)
      }
    },
  )
})

describe('TimelineBubble', () => {
  const MarkdownStub = {
    name: 'Markdown',
    props: ['value'],
    template: '<div data-testid="md">{{ value }}</div>',
  }
  const global = { stubs: { Markdown: MarkdownStub } }

  it('renders assistant content through the Markdown component with author badge and timestamp, no avatars', () => {
    const wrapper = mount(TimelineBubble, {
      props: {
        role: 'assistant',
        content: '## Title\n\n| a | b |\n|---|---|\n| 1 | 2 |',
        createdAt: '2026-12-14T00:05:00Z',
      },
      global,
    })

    expect(wrapper.text()).toContain('Purrcy')
    expect(wrapper.find('[data-testid="md"]').text()).toContain('## Title')
    expect(wrapper.find('time').exists()).toBe(true)
    expect(wrapper.find('img').exists()).toBe(false)
  })

  it('renders user content as plain text without markdown', () => {
    const wrapper = mount(TimelineBubble, {
      props: { role: 'user', content: '**not bold**', createdAt: '2026-12-14T00:05:00Z' },
      global,
    })

    expect(wrapper.find('[data-testid="md"]').exists()).toBe(false)
    expect(wrapper.find('p[data-role="user"]').text()).toBe('**not bold**')
  })

  it('renders attachment thumbnails for a user message when a loader is provided', () => {
    const wrapper = mount(TimelineBubble, {
      props: {
        role: 'user',
        content: 'look',
        createdAt: '2026-12-14T00:05:00Z',
        attachments: [{ attachment_id: 'att_1', width: 64, height: 32 }],
        loadAttachment: () => Promise.resolve(null),
      },
      global: {
        stubs: {
          ...global.stubs,
          AttachmentThumb: { template: '<button data-testid="attachment-thumb" />' },
        },
      },
    })

    expect(wrapper.find('[data-testid="bubble-attachments"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="bubble-attachments"]').classes()).toContain('mb-2')
    expect(wrapper.findAll('[data-testid="attachment-thumb"]')).toHaveLength(1)
  })

  it('omits empty text block and bottom attachment margin for image-only user bubbles', () => {
    const wrapper = mount(TimelineBubble, {
      props: {
        role: 'user',
        content: '',
        createdAt: '2026-12-14T00:05:00Z',
        attachments: [{ attachment_id: 'att_1', width: 64, height: 32 }],
        loadAttachment: () => Promise.resolve(null),
      },
      global: {
        stubs: {
          ...global.stubs,
          AttachmentThumb: { template: '<button data-testid="attachment-thumb" />' },
        },
      },
    })

    const attWrap = wrapper.find('[data-testid="bubble-attachments"]')
    expect(attWrap.exists()).toBe(true)
    expect(attWrap.classes()).not.toContain('mb-2')
    expect(wrapper.find('p[data-role="user"]').exists()).toBe(false)
  })

  it('omits empty Markdown block and bottom attachment margin for image-only assistant bubbles', () => {
    const wrapper = mount(TimelineBubble, {
      props: {
        role: 'assistant',
        content: '',
        createdAt: '2026-12-14T00:05:00Z',
        attachments: [{ attachment_id: 'att_2', width: 64, height: 32 }],
        loadAttachment: () => Promise.resolve(null),
      },
      global: {
        stubs: {
          ...global.stubs,
          AttachmentThumb: { template: '<button data-testid="attachment-thumb" />' },
        },
      },
    })

    const attWrap = wrapper.find('[data-testid="bubble-attachments"]')
    expect(attWrap.exists()).toBe(true)
    expect(attWrap.classes()).not.toContain('mb-2')
    expect(wrapper.find('[data-testid="md"]').exists()).toBe(false)
  })
})
