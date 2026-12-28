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
    <div class="flex items-center gap-1.5">
      <button
        type="button"
        role="combobox"
        :aria-expanded="open"
        :disabled="disabled"
        :data-testid="`${testId}-trigger`"
        class="flex min-w-0 flex-1 items-center justify-between gap-2 rounded-md border border-accented bg-default px-2.5 py-1.5 text-left text-sm text-highlighted transition-colors hover:border-inverted/30 focus:outline-none focus-visible:ring-2 focus-visible:ring-primary disabled:cursor-not-allowed disabled:opacity-50"
        @click="toggleOpen"
      >
        <span
          v-if="modelValue"
          class="flex min-w-0 items-center gap-1.5 truncate"
        >
          <UBadge
            v-if="selectedOption?.provider_name"
            color="primary"
            variant="subtle"
            size="xs"
            class="shrink-0"
          >
            {{ selectedOption.provider_name }}
          </UBadge>
          <span class="truncate font-mono text-xs text-highlighted">
            {{ selectedOption ? selectedOption.label : modelValue }}
          </span>
        </span>
        <span
          v-else
          class="truncate text-xs text-dimmed"
        >
          {{ loading ? 'Loading models…' : placeholder }}
        </span>
        <UIcon
          name="i-lucide-chevron-down"
          class="size-4 shrink-0 text-muted transition-transform duration-200"
          :class="{ 'rotate-180': open }"
        />
      </button>

      <UButton
        v-if="clearable && modelValue"
        type="button"
        size="sm"
        color="neutral"
        variant="ghost"
        square
        icon="i-lucide-x"
        :data-testid="`${testId}-clear`"
        aria-label="Clear selection"
        @click="handleClear"
      />
    </div>

    <div
      v-if="open"
      role="listbox"
      :data-testid="`${testId}-dropdown`"
      class="absolute z-50 mt-1.5 w-full overflow-hidden rounded-lg border border-default bg-default shadow-lg"
    >
      <div class="border-b border-default p-2">
        <input
          ref="searchInputEl"
          v-model="query"
          type="search"
          :data-testid="`${testId}-search`"
          :placeholder="searchPlaceholder"
          class="w-full rounded-md border border-accented bg-muted/40 px-2.5 py-1.5 text-xs text-highlighted placeholder:text-dimmed focus:border-primary focus:outline-none"
          @keydown.esc.stop.prevent="close"
          @keydown.enter.prevent="handleEnter"
        >
      </div>

      <div class="max-h-60 overflow-y-auto p-1">
        <button
          v-if="clearable && modelValue"
          type="button"
          class="flex w-full items-center justify-between rounded-md px-2.5 py-1.5 text-left text-xs text-muted hover:bg-elevated hover:text-highlighted"
          @click="handleClear"
        >
          <span>{{ clearLabel }}</span>
        </button>

        <button
          v-if="customQueryOption"
          type="button"
          :data-testid="`${testId}-custom-option`"
          class="flex w-full items-center justify-between gap-2 rounded-md px-2.5 py-1.5 text-left text-xs text-primary hover:bg-primary/10"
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
          class="flex w-full items-center justify-between gap-2 rounded-md px-2.5 py-1.5 text-left text-xs transition-colors hover:bg-elevated"
          :class="
            opt.id === modelValue && (!providerId || opt.provider_id === providerId)
              ? 'bg-primary/10 text-primary'
              : 'text-default'
          "
          @click="chooseOption(opt.id, opt.provider_id ?? null)"
        >
          <div class="min-w-0 flex-1">
            <div class="truncate font-medium">
              {{ opt.label }}
            </div>
            <div class="truncate font-mono text-[11px] text-muted">
              {{ opt.id }}
            </div>
          </div>
          <UBadge
            v-if="opt.supports_vision"
            color="primary"
            variant="subtle"
            size="xs"
            class="shrink-0"
            title="This model accepts image inputs"
          >
            vision
          </UBadge>
          <UBadge
            v-if="opt.provider_name"
            color="neutral"
            variant="subtle"
            size="xs"
            class="shrink-0"
          >
            {{ opt.provider_name }}
          </UBadge>
        </button>

        <p
          v-if="filteredOptions.length === 0 && !customQueryOption"
          class="px-2.5 py-3 text-center text-xs text-muted"
        >
          {{ loading ? 'Loading models…' : 'No matching models. Type a custom model ID above.' }}
        </p>

        <p
          v-if="filteredOptions.length > MAX_VISIBLE_OPTIONS"
          class="border-t border-default px-2.5 py-1.5 text-center text-[11px] text-muted"
        >
          Showing {{ MAX_VISIBLE_OPTIONS }} of {{ filteredOptions.length }} models — type to narrow results.
        </p>
      </div>
    </div>
  </div>
</template>
