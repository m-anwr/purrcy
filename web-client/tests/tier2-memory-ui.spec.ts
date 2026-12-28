import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'
import MemorySettings from '../app/components/MemorySettings.vue'
import TurnTraceDrawer from '../app/components/TurnTraceDrawer.vue'
import type {
  MemoryEntryItem,
  MemoryListResponse,
  RollingSummaryResponse,
  TurnTraceResponse,
} from '../app/types/generated/types.gen'
import { deleteMemory, fetchMemories, updateMemory } from '../app/utils/memoryClient'

const UButtonStub = defineComponent({
  name: 'UButton',
  props: {
    loading: { type: Boolean, default: false },
    disabled: { type: Boolean, default: false },
    type: { type: String, default: 'button' },
  },
  emits: ['click'],
  template:
    '<button :type="type" :disabled="disabled || loading" @click="$emit(\'click\', $event)"><slot /></button>',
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

const USlideoverStub = defineComponent({
  name: 'USlideover',
  props: {
    open: { type: Boolean, default: false },
  },
  template: '<div v-if="open" data-testid="slideover"><slot name="body" /></div>',
})

const UCardStub = defineComponent({
  name: 'UCard',
  template: '<div><slot name="header" /><slot /><slot name="footer" /></div>',
})

const UInputStub = defineComponent({
  name: 'UInput',
  props: { modelValue: { type: String, default: '' } },
  emits: ['update:modelValue'],
  template: '<input :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)">',
})

const UCheckboxStub = defineComponent({
  name: 'UCheckbox',
  props: { modelValue: { type: Boolean, default: false }, label: { type: String, default: '' } },
  emits: ['update:modelValue'],
  template: '<input type="checkbox" :checked="modelValue" @change="$emit(\'update:modelValue\', $event.target.checked)">',
})

const UTextareaStub = defineComponent({
  name: 'UTextarea',
  props: { modelValue: { type: String, default: '' } },
  emits: ['update:modelValue'],
  template: '<textarea :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" />',
})

const USelectStub = defineComponent({
  name: 'USelect',
  props: {
    modelValue: { type: String, default: '' },
    items: { type: Array as () => Array<{ label: string, value: string }>, default: () => [] },
  },
  emits: ['update:modelValue'],
  template:
    '<select :value="modelValue" @change="$emit(\'update:modelValue\', $event.target.value)"><option v-for="i in items" :key="i.value" :value="i.value">{{ i.label }}</option></select>',
})

const UEmptyStub = defineComponent({
  name: 'UEmpty',
  props: { title: { type: String, default: '' }, description: { type: String, default: '' } },
  template: '<div><p>{{ title }}</p><p>{{ description }}</p></div>',
})

const EMPTY_SUMMARY: RollingSummaryResponse = {
  summary_text: '',
  last_summarized_turn_seq: 0,
  updated_at: null,
  chunk_count: 0,
}

const SAMPLE_ENTRIES: MemoryEntryItem[] = [
  {
    id: 'mem-1',
    text: 'User prefers dark roast Ethiopian coffee.',
    category: 'preference',
    source_turn_id: 'turn_1',
    created_at: '2026-12-14T10:00:00Z',
    updated_at: '2026-12-14T10:00:00Z',
    active: true,
    invalidated_at: null,
    invalidated_reason: null,
    score: 0.87,
  },
  {
    id: 'mem-2',
    text: 'User used to edit code in Vim.',
    category: 'preference',
    source_turn_id: 'turn_1',
    created_at: '2026-12-14T10:00:00Z',
    updated_at: '2026-12-14T10:05:00Z',
    active: false,
    invalidated_at: '2026-12-14T10:05:00Z',
    invalidated_reason: 'User switched to Helix',
    score: null,
  },
]

describe('memoryClient Tier 2 REST helpers', () => {
  it('calls GET /api/memories with query params, PATCH, and DELETE', async () => {
    const listResp: MemoryListResponse = { entries: SAMPLE_ENTRIES, total: 2 }
    const updatedEntry: MemoryEntryItem = {
      ...SAMPLE_ENTRIES[0]!,
      text: 'User prefers double espresso.',
    }
    const deletedEntry: MemoryEntryItem = {
      ...SAMPLE_ENTRIES[0]!,
      active: false,
      invalidated_at: '2026-12-14T11:00:00Z',
      invalidated_reason: 'Forgotten by user',
    }

    const authorizedFetch = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify(listResp), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify(updatedEntry), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify(deletedEntry), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )

    const loaded = await fetchMemories(authorizedFetch, 'http://127.0.0.1:8787', {
      q: 'coffee',
      category: 'preference',
      includeInvalidated: true,
    })
    expect(loaded.total).toBe(2)
    expect(authorizedFetch).toHaveBeenNthCalledWith(
      1,
      'http://127.0.0.1:8787',
      '/api/memories?q=coffee&category=preference&include_invalidated=true',
      { method: 'GET' },
    )

    const pagedFetch = vi.fn().mockResolvedValueOnce(
      new Response(JSON.stringify({ entries: [SAMPLE_ENTRIES[1]], total: 142 }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    const paged = await fetchMemories(pagedFetch, 'http://127.0.0.1:8787', {
      limit: 100,
      offset: 100,
    })
    expect(paged.total).toBe(142)
    expect(pagedFetch).toHaveBeenCalledWith(
      'http://127.0.0.1:8787',
      '/api/memories?limit=100&offset=100',
      { method: 'GET' },
    )

    const patched = await updateMemory(authorizedFetch, 'http://127.0.0.1:8787', 'mem-1', {
      text: 'User prefers double espresso.',
      category: 'preference',
    })
    expect(patched.text).toBe('User prefers double espresso.')
    expect(authorizedFetch).toHaveBeenNthCalledWith(
      2,
      'http://127.0.0.1:8787',
      '/api/memories/mem-1',
      {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          text: 'User prefers double espresso.',
          category: 'preference',
        }),
      },
    )

    const forgotten = await deleteMemory(authorizedFetch, 'http://127.0.0.1:8787', 'mem-1')
    expect(forgotten.active).toBe(false)
    expect(authorizedFetch).toHaveBeenNthCalledWith(
      3,
      'http://127.0.0.1:8787',
      '/api/memories/mem-1',
      { method: 'DELETE' },
    )
  })
})

describe('MemorySettings Tier 2 Memory Entries UI', () => {
  it('supports search, category pills, show invalidated, inline edit, and confirmed forget', async () => {
    const onSearchMemories = vi.fn().mockResolvedValue(undefined)
    const onUpdateMemory = vi.fn().mockResolvedValue(undefined)
    const onForgetMemory = vi.fn().mockResolvedValue(undefined)

    const wrapper = mount(MemorySettings, {
      props: {
        summary: EMPTY_SUMMARY,
        loading: false,
        resetting: false,
        errorMessage: null,
        onRefresh: vi.fn().mockResolvedValue(undefined),
        onReset: vi.fn().mockResolvedValue(undefined),
        memories: SAMPLE_ENTRIES,
        loadingMemories: false,
        memoriesError: null,
        onSearchMemories,
        onUpdateMemory,
        onForgetMemory,
      },
      global: {
        stubs: {
          UButton: UButtonStub,
          UBadge: UBadgeStub,
          UAlert: UAlertStub,
          UCard: UCardStub,
          UInput: UInputStub,
          UCheckbox: UCheckboxStub,
          UTextarea: UTextareaStub,
          USelect: USelectStub,
          UEmpty: UEmptyStub,
        },
      },
    })

    // Shows active entry and invalidated entry with reason
    expect(wrapper.text()).toContain('User prefers dark roast Ethiopian coffee.')
    expect(wrapper.text()).toContain('User switched to Helix')

    // Click category pill -> triggers search with category='project'
    await wrapper.get('[data-testid="memory-category-pill-project"]').trigger('click')
    expect(onSearchMemories).toHaveBeenLastCalledWith({
      q: '',
      category: 'project',
      includeInvalidated: false,
    })

    // Toggle "Show invalidated"
    const checkbox = wrapper.get('[data-testid="memory-show-invalidated"]')
    await checkbox.setValue(true)
    expect(onSearchMemories).toHaveBeenLastCalledWith({
      q: '',
      category: 'project',
      includeInvalidated: true,
    })

    // Inline edit active entry
    const editBtn = wrapper.findAll('button').find((b) => b.text().trim() === 'Edit')
    expect(editBtn).toBeDefined()
    await editBtn!.trigger('click')
    await wrapper.get('[data-testid="memory-edit-input"]').setValue('User prefers oat cortado.')
    await wrapper.get('[data-testid="memory-edit-save"]').trigger('click')
    await flushPromises()
    expect(onUpdateMemory).toHaveBeenCalledWith('mem-1', {
      text: 'User prefers oat cortado.',
      category: 'preference',
    })

    // Confirmed forget requires explicit confirmation
    const forgetBtn = wrapper.findAll('button').find((b) => b.text().trim() === 'Forget')
    expect(forgetBtn).toBeDefined()
    await forgetBtn!.trigger('click')
    expect(onForgetMemory).not.toHaveBeenCalled()
    const confirmBtn = wrapper
      .findAll('button')
      .find((b) => b.text().trim() === 'Confirm forget')
    expect(confirmBtn).toBeDefined()
    await confirmBtn!.trigger('click')
    await flushPromises()
    expect(onForgetMemory).toHaveBeenCalledWith('mem-1')
  })

  it('displays totalMemories in the count badge and triggers Load more when truncated', async () => {
    const onLoadMoreMemories = vi.fn().mockResolvedValue(undefined)
    const wrapper = mount(MemorySettings, {
      props: {
        summary: EMPTY_SUMMARY,
        loading: false,
        resetting: false,
        errorMessage: null,
        onRefresh: vi.fn().mockResolvedValue(undefined),
        onReset: vi.fn().mockResolvedValue(undefined),
        memories: SAMPLE_ENTRIES,
        totalMemories: 142,
        loadingMemories: false,
        loadingMoreMemories: false,
        memoriesError: null,
        onSearchMemories: vi.fn().mockResolvedValue(undefined),
        onLoadMoreMemories,
      },
      global: {
        stubs: {
          UButton: UButtonStub,
          UBadge: UBadgeStub,
          UAlert: UAlertStub,
          UCard: UCardStub,
          UInput: UInputStub,
          UCheckbox: UCheckboxStub,
          UTextarea: UTextareaStub,
          USelect: USelectStub,
          UEmpty: UEmptyStub,
        },
      },
    })

    expect(wrapper.get('[data-testid="memory-entries-count"]').text().trim()).toBe('142')
    expect(wrapper.text()).toContain('Showing 2 of 142')

    const loadMoreBtn = wrapper.get('[data-testid="memory-load-more"]')
    await loadMoreBtn.trigger('click')
    expect(onLoadMoreMemories).toHaveBeenCalledTimes(1)
  })
})

describe('TurnTraceDrawer memory_trace rendering', () => {
  it('renders Extraction in progress + Refresh and updates to completed operations on refresh', async () => {
    const pendingTrace: TurnTraceResponse = {
      turn_id: 'turn_mem_1',
      status: 'completed',
      started_at: '2026-12-14T10:00:00Z',
      completed_at: '2026-12-14T10:00:01Z',
      model_provider: 'openai',
      model_id: 'openai/gpt-4o',
      fallback_used: false,
      prompt_tokens: 120,
      completion_tokens: 45,
      latency_ms: 420,
      error_code: null,
      error_message: null,
      tool_runs: [],
      memory_trace: {
        rolling_summary_included: true,
        tier1_turn_count: 3,
        tier1_tokens: 450,
        tier1_budget_tokens: 16000,
        retrieved_memories: [
          {
            id: 'mem-1',
            text: 'User prefers dark roast coffee.',
            category: 'preference',
            score: 0.88,
          },
        ],
        extraction: {
          status: 'pending',
        },
      },
    }

    const completedTrace: TurnTraceResponse = {
      ...pendingTrace,
      memory_trace: {
        ...pendingTrace.memory_trace,
        extraction: {
          status: 'completed',
          model: 'openai/gpt-4o-mini',
          latency_ms: 215,
          scrubber_redactions: 1,
          operations: [
            {
              op: 'ADD',
              target_id: 'mem-9',
              text: 'User lives in Helsinki.',
              category: 'fact',
              reason: 'Stated city of residence',
            },
          ],
        },
      },
    }

    const fetchTrace = vi
      .fn()
      .mockResolvedValueOnce(pendingTrace)
      .mockResolvedValueOnce(completedTrace)

    const wrapper = mount(TurnTraceDrawer, {
      props: {
        open: true,
        turnId: 'turn_mem_1',
        fetchTrace,
      },
      global: {
        stubs: {
          USlideover: USlideoverStub,
          UButton: UButtonStub,
          UBadge: UBadgeStub,
          UAlert: UAlertStub,
          UCard: UCardStub,
        },
      },
    })

    await flushPromises()
    expect(wrapper.text()).toContain('Rolling Summary included')
    expect(wrapper.text()).toContain('User prefers dark roast coffee.')
    expect(wrapper.text()).toContain('score 0.88')
    expect(wrapper.text()).toContain('Extraction in progress…')

    // Click inline Refresh button -> reloads trace with completed ADD operation & redaction badge
    await wrapper.get('[data-testid="memory-extraction-refresh"]').trigger('click')
    await flushPromises()

    expect(fetchTrace).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('ADD')
    expect(wrapper.text()).toContain('User lives in Helsinki.')
    expect(wrapper.text()).toContain('1 secret redaction')
  })
})
