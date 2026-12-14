<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import type { ModelOption } from '../types/generated/types.gen'

const MAX_VISIBLE_OPTIONS = 80

const props = withDefaults(
  defineProps<{
    modelValue: string
    providerId?: string | null
    options: ModelOption[]
    placeholder?: string
    searchPlaceholder?: string
    clearable?: boolean
    clearLabel?: string
    disabled?: boolean
    loading?: boolean
    testId?: string
    resetAfterSelect?: boolean
  }>(),
  {
    providerId: null,
    placeholder: 'Select a model…',
    searchPlaceholder: 'Search models or type custom ID…',
    clearable: false,
    clearLabel: 'Inherit chat model',
    disabled: false,
    loading: false,
    testId: 'model-search-select',
    resetAfterSelect: false,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: string]
  select: [payload: { modelId: string; providerId: string | null }]
}>()

const rootEl = ref<HTMLElement | null>(null)
const searchInputEl = ref<HTMLInputElement | null>(null)
const open = ref(false)
const query = ref('')

const selectedOption = computed(() => {
  if (!props.modelValue) {
    return null
  }
  return (
    props.options.find(
      (opt) =>
        opt.id === props.modelValue
        && (!props.providerId || !opt.provider_id || opt.provider_id === props.providerId),
    ) ?? null
  )
})

const filteredOptions = computed(() => {
  const q = query.value.trim().toLowerCase()
  if (!q) {
    return props.options
  }
  return props.options.filter((opt) => {
    return (
      opt.id.toLowerCase().includes(q)
      || opt.label.toLowerCase().includes(q)
      || (opt.provider_name?.toLowerCase().includes(q) ?? false)
    )
  })
})

const visibleOptions = computed(() => filteredOptions.value.slice(0, MAX_VISIBLE_OPTIONS))

const customQueryOption = computed(() => {
  const trimmed = query.value.trim()
  if (!trimmed) {
    return null
  }
  const exactMatch = props.options.some((opt) => opt.id.toLowerCase() === trimmed.toLowerCase())
  return exactMatch ? null : trimmed
})

function toggleOpen(): void {
  if (props.disabled) {
    return
  }
  open.value = !open.value
  if (open.value) {
    query.value = ''
    void nextTick(() => {
      searchInputEl.value?.focus()
    })
  }
}

function close(): void {
  open.value = false
  query.value = ''
}

function chooseOption(modelId: string, providerId: string | null): void {
  if (!props.resetAfterSelect) {
    emit('update:modelValue', modelId)
  }
  emit('select', { modelId, providerId })
  close()
}

function handleClear(): void {
  emit('update:modelValue', '')
  emit('select', { modelId: '', providerId: null })
  close()
}

function handleEnter(): void {
  const first = visibleOptions.value[0]
  if (first) {
    chooseOption(first.id, first.provider_id ?? null)
    return
  }
  if (customQueryOption.value) {
    chooseOption(customQueryOption.value, props.providerId ?? null)
  }
}

function onDocumentClick(event: MouseEvent): void {
  if (!open.value) {
    return
  }
  const target = event.target as Node | null
  if (rootEl.value && target && !rootEl.value.contains(target)) {
    close()
  }
}

onMounted(() => {
  if (typeof document !== 'undefined') {
    document.addEventListener('mousedown', onDocumentClick)
  }
})

onBeforeUnmount(() => {
  if (typeof document !== 'undefined') {
    document.removeEventListener('mousedown', onDocumentClick)
  }
})
</script>

<template>
  <div
    ref="rootEl"
    class="relative"
    :data-testid="testId"
  >
    <div class="flex items-center gap-1">
      <button
        type="button"
        role="combobox"
        :aria-expanded="open"
        :disabled="disabled"
        :data-testid="`${testId}-trigger`"
        class="flex min-w-0 flex-1 items-center justify-between gap-2 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-left text-xs text-slate-900 transition-colors hover:border-slate-400 focus:border-emerald-500 focus:outline-none disabled:cursor-not-allowed disabled:opacity-50 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100 dark:hover:border-slate-600"
        @click="toggleOpen"
      >
        <span
          v-if="modelValue"
          class="flex min-w-0 items-center gap-1.5 truncate"
        >
          <span
            v-if="selectedOption?.provider_name"
            class="shrink-0 rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700 dark:bg-slate-800 dark:text-emerald-300"
          >
            {{ selectedOption.provider_name }}
          </span>
          <span class="truncate font-mono text-xs text-slate-900 dark:text-slate-100">
            {{ selectedOption ? selectedOption.label : modelValue }}
          </span>
        </span>
        <span
          v-else
          class="truncate text-slate-400 dark:text-slate-500"
        >
          {{ loading ? 'Loading models…' : placeholder }}
        </span>
        <span class="shrink-0 text-[10px] text-slate-500 dark:text-slate-400">
          {{ open ? '▴' : '▾' }}
        </span>
      </button>

      <button
        v-if="clearable && modelValue"
        type="button"
        :data-testid="`${testId}-clear`"
        title="Clear selection"
        class="shrink-0 rounded-lg border border-slate-300 bg-slate-50 px-2 py-1.5 text-xs text-slate-500 hover:bg-slate-100 hover:text-slate-800 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-200"
        @click="handleClear"
      >
        ×
      </button>
    </div>

    <div
      v-if="open"
      role="listbox"
      :data-testid="`${testId}-dropdown`"
      class="absolute z-50 mt-1 w-full overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xl dark:border-slate-700 dark:bg-slate-900"
    >
      <div class="border-b border-slate-200 p-2 dark:border-slate-800">
        <input
          ref="searchInputEl"
          v-model="query"
          type="search"
          :data-testid="`${testId}-search`"
          :placeholder="searchPlaceholder"
          class="w-full rounded-lg border border-slate-300 bg-slate-50 px-2.5 py-1.5 text-xs text-slate-900 placeholder:text-slate-400 focus:border-emerald-500 focus:outline-none dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100 dark:placeholder:text-slate-500"
          @keydown.esc.stop.prevent="close"
          @keydown.enter.prevent="handleEnter"
        >
      </div>

      <div class="max-h-56 overflow-y-auto p-1">
        <button
          v-if="clearable && modelValue"
          type="button"
          class="flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left text-xs text-slate-500 hover:bg-slate-100 hover:text-slate-800 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-200"
          @click="handleClear"
        >
          <span>{{ clearLabel }}</span>
        </button>

        <button
          v-if="customQueryOption"
          type="button"
          :data-testid="`${testId}-custom-option`"
          class="flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-emerald-700 hover:bg-emerald-50 dark:text-emerald-300 dark:hover:bg-emerald-950/50"
          @click="chooseOption(customQueryOption, providerId ?? null)"
        >
          <span class="truncate">
            Use custom model: <span class="font-mono font-semibold">{{ customQueryOption }}</span>
          </span>
        </button>

        <button
          v-for="opt in visibleOptions"
          :key="`${opt.provider_id ?? ''}:${opt.id}`"
          type="button"
          role="option"
          :aria-selected="opt.id === modelValue && (!providerId || opt.provider_id === providerId)"
          class="flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors hover:bg-slate-100 dark:hover:bg-slate-800"
          :class="
            opt.id === modelValue && (!providerId || opt.provider_id === providerId)
              ? 'bg-emerald-50 text-emerald-800 dark:bg-emerald-950/50 dark:text-emerald-200'
              : 'text-slate-800 dark:text-slate-200'
          "
          @click="chooseOption(opt.id, opt.provider_id ?? null)"
        >
          <div class="min-w-0 flex-1">
            <div class="truncate font-medium">
              {{ opt.label }}
            </div>
            <div class="truncate font-mono text-[10px] text-slate-500 dark:text-slate-400">
              {{ opt.id }}
            </div>
          </div>
          <span
            v-if="opt.provider_name"
            class="shrink-0 rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600 dark:bg-slate-800 dark:text-slate-300"
          >
            {{ opt.provider_name }}
          </span>
        </button>

        <p
          v-if="filteredOptions.length === 0 && !customQueryOption"
          class="px-2.5 py-3 text-center text-xs text-slate-500"
        >
          {{ loading ? 'Loading models…' : 'No matching models. Type a custom model ID above.' }}
        </p>

        <p
          v-if="filteredOptions.length > MAX_VISIBLE_OPTIONS"
          class="border-t border-slate-200 px-2.5 py-1.5 text-center text-[10px] text-slate-500 dark:border-slate-800"
        >
          Showing {{ MAX_VISIBLE_OPTIONS }} of {{ filteredOptions.length }} models — type to narrow results.
        </p>
      </div>
    </div>
  </div>
</template>
