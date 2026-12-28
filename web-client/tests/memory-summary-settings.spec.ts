import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'
import MemorySettings from '../app/components/MemorySettings.vue'
import type { RollingSummaryResponse } from '../app/types/generated/types.gen'
import { fetchRollingSummary, resetRollingSummary } from '../app/utils/memoryClient'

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
  template: '<span data-testid="badge"><slot /></span>',
})

const UAlertStub = defineComponent({
  name: 'UAlert',
  props: {
    title: { type: String, default: '' },
    description: { type: String, default: '' },
  },
  template: '<div data-testid="alert"><strong>{{ title }}</strong><span>{{ description }}</span><slot name="actions" /></div>',
})

const UCardStub = defineComponent({
  name: 'UCard',
  template: '<div><slot name="header" /><slot /><slot name="footer" /></div>',
})

const UEmptyStub = defineComponent({
  name: 'UEmpty',
  props: {
    title: { type: String, default: '' },
    description: { type: String, default: '' },
  },
  template: '<div><p>{{ title }}</p><p>{{ description }}</p></div>',
})

const SAMPLE_SUMMARY: RollingSummaryResponse = {
  summary_text: 'User is building Purrcy v1 on Linux with FastAPI and Nuxt 4.',
  last_summarized_turn_seq: 20,
  updated_at: '2026-12-14T16:30:00Z',
  chunk_count: 2,
}

const EMPTY_SUMMARY: RollingSummaryResponse = {
  summary_text: '',
  last_summarized_turn_seq: 20,
  updated_at: '2026-12-14T16:35:00Z',
  chunk_count: 2,
}

describe('memoryClient Rolling Summary REST helpers', () => {
  it('fetches and resets the Rolling Summary via authorizedFetch', async () => {
    const authorizedFetch = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify(SAMPLE_SUMMARY), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify(EMPTY_SUMMARY), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )

    const loaded = await fetchRollingSummary(authorizedFetch, 'http://127.0.0.1:8787')
    expect(loaded).toEqual(SAMPLE_SUMMARY)
    expect(authorizedFetch).toHaveBeenNthCalledWith(
      1,
      'http://127.0.0.1:8787',
      '/api/memories/summary',
      { method: 'GET' },
    )

    const reset = await resetRollingSummary(authorizedFetch, 'http://127.0.0.1:8787')
    expect(reset).toEqual(EMPTY_SUMMARY)
    expect(authorizedFetch).toHaveBeenNthCalledWith(
      2,
      'http://127.0.0.1:8787',
      '/api/memories/summary',
      { method: 'DELETE' },
    )
  })
})

describe('MemorySettings Rolling Summary card', () => {
  it('renders current Rolling Summary and requires confirmation before resetting', async () => {
    const onRefresh = vi.fn().mockResolvedValue(undefined)
    const onReset = vi.fn().mockResolvedValue(undefined)

    const wrapper = mount(MemorySettings, {
      props: {
        summary: SAMPLE_SUMMARY,
        loading: false,
        resetting: false,
        errorMessage: null,
        onRefresh,
        onReset,
      },
      global: {
        stubs: {
          UButton: UButtonStub,
          UBadge: UBadgeStub,
          UAlert: UAlertStub,
          UCard: UCardStub,
          UEmpty: UEmptyStub,
        },
      },
    })

    expect(wrapper.text()).toContain('Rolling Summary')
    expect(wrapper.text()).toContain(SAMPLE_SUMMARY.summary_text)
    expect(wrapper.text()).toContain('2 chunks')

    // Click "Reset summary" -> enters confirmation state without calling onReset yet
    const resetBtn = wrapper
      .findAll('button')
      .find((btn) => btn.text().includes('Reset summary'))
    expect(resetBtn).toBeDefined()
    await resetBtn!.trigger('click')
    expect(onReset).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('Confirm reset')

    // Clicking Cancel aborts without calling onReset
    const cancelBtn = wrapper.findAll('button').find((btn) => btn.text().includes('Cancel'))
    expect(cancelBtn).toBeDefined()
    await cancelBtn!.trigger('click')
    expect(onReset).not.toHaveBeenCalled()
    expect(wrapper.text()).not.toContain('Confirm reset')

    // Re-open confirmation and confirm reset
    const resetBtnAgain = wrapper
      .findAll('button')
      .find((btn) => btn.text().includes('Reset summary'))
    expect(resetBtnAgain).toBeDefined()
    await resetBtnAgain!.trigger('click')
    const confirmBtn = wrapper
      .findAll('button')
      .find((btn) => btn.text().includes('Confirm reset'))
    expect(confirmBtn).toBeDefined()
    await confirmBtn!.trigger('click')
    await flushPromises()

    expect(onReset).toHaveBeenCalledTimes(1)
  })

  it('shows empty state and disables Reset summary when no summary exists', () => {
    const wrapper = mount(MemorySettings, {
      props: {
        summary: EMPTY_SUMMARY,
        loading: false,
        resetting: false,
        errorMessage: null,
        onRefresh: vi.fn(),
        onReset: vi.fn(),
      },
      global: {
        stubs: {
          UButton: UButtonStub,
          UBadge: UBadgeStub,
          UAlert: UAlertStub,
          UCard: UCardStub,
          UEmpty: UEmptyStub,
        },
      },
    })

    expect(wrapper.text()).toContain('No Rolling Summary yet')
    const resetBtn = wrapper
      .findAll('button')
      .find((btn) => btn.text().includes('Reset summary'))
    expect(resetBtn).toBeDefined()
    expect(resetBtn!.attributes('disabled')).toBeDefined()
  })
})
