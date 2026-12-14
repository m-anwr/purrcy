<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type {
  MemoryEntryItem,
  MemoryUpdateRequest,
  RollingSummaryResponse,
} from '../types/generated/types.gen'
import type { MemoryCategory } from '../utils/memoryClient'

export interface MemoryFilterState {
  q: string
  category: MemoryCategory | 'all'
  includeInvalidated: boolean
}

const CATEGORY_PILLS: Array<{ id: MemoryCategory | 'all'; label: string }> = [
  { id: 'all', label: 'All' },
  { id: 'fact', label: 'Fact' },
  { id: 'preference', label: 'Preference' },
  { id: 'project', label: 'Project' },
  { id: 'person', label: 'Person' },
  { id: 'rule', label: 'Rule' },
]

const props = withDefaults(
  defineProps<{
    summary: RollingSummaryResponse | null
    loading: boolean
    resetting: boolean
    errorMessage: string | null
    onRefresh: () => Promise<void>
    onReset: () => Promise<void>
    memories?: MemoryEntryItem[]
    loadingMemories?: boolean
    memoriesError?: string | null
    searchQuery?: string
    selectedCategory?: MemoryCategory | 'all'
    includeInvalidated?: boolean
    onSearchMemories?: (filters: MemoryFilterState) => Promise<void>
    onUpdateMemory?: (memoryId: string, body: MemoryUpdateRequest) => Promise<void>
    onForgetMemory?: (memoryId: string) => Promise<void>
  }>(),
  {
    memories: () => [],
    loadingMemories: false,
    memoriesError: null,
    searchQuery: '',
    selectedCategory: 'all',
    includeInvalidated: false,
    onSearchMemories: undefined,
    onUpdateMemory: undefined,
    onForgetMemory: undefined,
  },
)

const confirmingReset = ref(false)
const localQuery = ref(props.searchQuery)
const localCategory = ref<MemoryCategory | 'all'>(props.selectedCategory)
const localIncludeInvalidated = ref(props.includeInvalidated)

watch(
  () => [props.searchQuery, props.selectedCategory, props.includeInvalidated] as const,
  ([nextQuery, nextCategory, nextInvalidated]) => {
    localQuery.value = nextQuery
    localCategory.value = nextCategory
    localIncludeInvalidated.value = nextInvalidated
  },
)

const editingId = ref<string | null>(null)
const editText = ref('')
const editCategory = ref<MemoryCategory>('fact')
const savingEdit = ref(false)

const confirmingForgetId = ref<string | null>(null)
const forgettingId = ref<string | null>(null)

const summaryText = computed(() => props.summary?.summary_text.trim() ?? '')
const hasSummary = computed(() => summaryText.value.length > 0)

const chunkLabel = computed(() => {
  const count = props.summary?.chunk_count ?? 0
  if (count <= 0) {
    return null
  }
  return count === 1 ? '1 chunk' : `${count} chunks`
})

function formatTimestamp(raw: string | null | undefined): string | null {
  if (!raw) {
    return null
  }
  const parsed = new Date(raw)
  if (Number.isNaN(parsed.getTime())) {
    return raw
  }
  return parsed.toLocaleString()
}

const formattedUpdatedAt = computed(() => formatTimestamp(props.summary?.updated_at))

function categoryBadgeColor(category: MemoryCategory) {
  switch (category) {
    case 'preference':
      return 'primary'
    case 'project':
      return 'info'
    case 'person':
      return 'success'
    case 'rule':
      return 'warning'
    default:
      return 'neutral'
  }
}

async function triggerSearch(): Promise<void> {
  if (!props.onSearchMemories) {
    return
  }
  await props.onSearchMemories({
    q: localQuery.value,
    category: localCategory.value,
    includeInvalidated: localIncludeInvalidated.value,
  })
}

async function selectCategory(category: MemoryCategory | 'all'): Promise<void> {
  localCategory.value = category
  await triggerSearch()
}

async function toggleIncludeInvalidated(event: Event): Promise<void> {
  const target = event.target as HTMLInputElement
  localIncludeInvalidated.value = target.checked
  await triggerSearch()
}

function startEdit(entry: MemoryEntryItem): void {
  confirmingForgetId.value = null
  editingId.value = entry.id
  editText.value = entry.text
  editCategory.value = entry.category
}

function cancelEdit(): void {
  editingId.value = null
  editText.value = ''
}

async function handleSaveEdit(entryId: string): Promise<void> {
  if (!props.onUpdateMemory || !editText.value.trim()) {
    return
  }
  savingEdit.value = true
  try {
    await props.onUpdateMemory(entryId, {
      text: editText.value.trim(),
      category: editCategory.value,
    })
    editingId.value = null
  } catch {
    // Error is surfaced via props.memoriesError
  } finally {
    savingEdit.value = false
  }
}

async function handleConfirmForget(entryId: string): Promise<void> {
  if (!props.onForgetMemory) {
    return
  }
  forgettingId.value = entryId
  try {
    await props.onForgetMemory(entryId)
    confirmingForgetId.value = null
  } catch {
    // Error is surfaced via props.memoriesError
  } finally {
    forgettingId.value = null
  }
}

async function handleConfirmReset(): Promise<void> {
  try {
    await props.onReset()
    confirmingReset.value = false
  } catch {
    // Error message is surfaced via props.errorMessage
  }
}
</script>

<template>
  <div class="space-y-4">
    <!-- Tier 2 Long-Term Memory Entries -->
    <div
      v-if="onSearchMemories"
      data-testid="long-term-memory-card"
      class="space-y-3 rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-slate-900/60"
    >
      <div class="flex items-start justify-between gap-3">
        <div class="space-y-0.5">
          <div class="flex flex-wrap items-center gap-2">
            <h3 class="text-sm font-semibold text-slate-900 dark:text-slate-100">
              Memory Entries
            </h3>
            <UBadge
              color="neutral"
              variant="subtle"
              size="xs"
            >
              {{ memories.length }}
            </UBadge>
          </div>
          <p class="text-xs text-slate-500 dark:text-slate-400">
            Atomic personal facts, preferences, projects, people, and rules recalled automatically.
          </p>
        </div>

        <UButton
          size="xs"
          color="neutral"
          variant="soft"
          :loading="loadingMemories"
          @click="triggerSearch()"
        >
          Refresh
        </UButton>
      </div>

      <UAlert
        v-if="memoriesError"
        color="error"
        variant="subtle"
        :description="memoriesError"
      />

      <!-- Search input -->
      <form
        class="flex items-center gap-2"
        @submit.prevent="triggerSearch()"
      >
        <input
          v-model="localQuery"
          type="search"
          data-testid="memory-search-input"
          placeholder="Search memories..."
          class="min-w-0 flex-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-900 placeholder-slate-400 focus:border-emerald-500 focus:outline-none dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100 dark:placeholder-slate-500"
        >
        <UButton
          type="submit"
          size="xs"
          color="neutral"
          variant="soft"
          :loading="loadingMemories"
        >
          Search
        </UButton>
      </form>

      <!-- Category filter pills -->
      <div
        class="flex flex-wrap gap-1.5"
        role="group"
        aria-label="Filter memories by category"
      >
        <button
          v-for="pill in CATEGORY_PILLS"
          :key="pill.id"
          type="button"
          :data-testid="`memory-category-pill-${pill.id}`"
          :aria-pressed="localCategory === pill.id"
          class="rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition-colors"
          :class="
            localCategory === pill.id
              ? 'border-emerald-500/70 bg-emerald-50 text-emerald-800 dark:bg-emerald-950/50 dark:text-emerald-200'
              : 'border-slate-300 bg-white text-slate-600 hover:border-slate-400 hover:text-slate-900 dark:border-slate-700 dark:bg-slate-950/60 dark:text-slate-400 dark:hover:border-slate-600 dark:hover:text-slate-200'
          "
          @click="selectCategory(pill.id)"
        >
          {{ pill.label }}
        </button>
      </div>

      <!-- Show invalidated toggle -->
      <label class="flex cursor-pointer items-center gap-2 text-xs text-slate-700 dark:text-slate-300">
        <input
          type="checkbox"
          data-testid="memory-show-invalidated"
          :checked="localIncludeInvalidated"
          class="h-3.5 w-3.5 rounded border-slate-300 bg-white accent-emerald-600 dark:border-slate-700 dark:bg-slate-950 dark:accent-emerald-500"
          @change="toggleIncludeInvalidated"
        >
        <span>Show invalidated</span>
      </label>

      <!-- Entries list -->
      <div
        v-if="memories.length === 0"
        data-testid="memory-entries-empty"
        class="rounded-lg border border-dashed border-slate-300 bg-white/70 p-3 text-xs text-slate-500 dark:border-slate-800 dark:bg-slate-950/40 dark:text-slate-400"
      >
        No matching Memory Entries. Purrcy extracts durable memories automatically as you chat.
      </div>

      <ul
        v-else
        class="max-h-80 space-y-2 overflow-y-auto pr-0.5"
      >
        <li
          v-for="entry in memories"
          :key="entry.id"
          data-testid="memory-entry-item"
          class="space-y-2 rounded-lg border p-3 text-xs"
          :class="
            entry.active === false
              ? 'border-slate-200 bg-slate-100/70 opacity-75 dark:border-slate-800/70 dark:bg-slate-950/40'
              : 'border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-950/70'
          "
        >
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-1.5">
              <UBadge
                :color="categoryBadgeColor(entry.category)"
                variant="subtle"
                size="xs"
              >
                {{ entry.category }}
              </UBadge>
              <UBadge
                v-if="entry.active === false"
                color="warning"
                variant="subtle"
                size="xs"
              >
                Invalidated
              </UBadge>
              <span
                v-if="typeof entry.score === 'number'"
                class="font-mono text-[10px] text-slate-500"
              >
                {{ entry.score.toFixed(2) }}
              </span>
            </div>

            <div
              v-if="entry.active !== false && editingId !== entry.id"
              class="flex items-center gap-1.5"
            >
              <UButton
                size="xs"
                color="neutral"
                variant="ghost"
                @click="startEdit(entry)"
              >
                Edit
              </UButton>
              <UButton
                size="xs"
                color="error"
                variant="ghost"
                @click="confirmingForgetId = entry.id"
              >
                Forget
              </UButton>
            </div>
          </div>

          <!-- Inline edit form -->
          <div
            v-if="editingId === entry.id"
            data-testid="memory-edit-form"
            class="space-y-2"
          >
            <textarea
              v-model="editText"
              data-testid="memory-edit-input"
              rows="2"
              class="w-full rounded-lg border border-slate-300 bg-white p-2 text-xs text-slate-900 focus:border-emerald-500 focus:outline-none dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100"
            />
            <div class="flex flex-wrap items-center justify-between gap-2">
              <select
                v-model="editCategory"
                data-testid="memory-edit-category"
                class="rounded-md border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200"
              >
                <option value="fact">fact</option>
                <option value="preference">preference</option>
                <option value="project">project</option>
                <option value="person">person</option>
                <option value="rule">rule</option>
              </select>
              <div class="flex items-center gap-1.5">
                <UButton
                  size="xs"
                  color="primary"
                  variant="solid"
                  data-testid="memory-edit-save"
                  :loading="savingEdit"
                  :disabled="!editText.trim()"
                  @click="handleSaveEdit(entry.id)"
                >
                  Save
                </UButton>
                <UButton
                  size="xs"
                  color="neutral"
                  variant="ghost"
                  :disabled="savingEdit"
                  @click="cancelEdit"
                >
                  Cancel
                </UButton>
              </div>
            </div>
          </div>

          <!-- Display text -->
          <p
            v-else
            class="leading-relaxed"
            :class="entry.active === false ? 'text-slate-500 line-through dark:text-slate-400' : 'text-slate-800 dark:text-slate-200'"
          >
            {{ entry.text }}
          </p>

          <!-- Invalidated metadata -->
          <div
            v-if="entry.active === false"
            data-testid="memory-invalidated-meta"
            class="rounded-md border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-[11px] text-slate-500 dark:border-slate-800/80 dark:bg-slate-900/60 dark:text-slate-400"
          >
            <span v-if="entry.invalidated_reason">
              Reason: {{ entry.invalidated_reason }}
            </span>
            <span v-if="entry.invalidated_at">
              · {{ formatTimestamp(entry.invalidated_at) }}
            </span>
          </div>

          <!-- Confirmed Forget prompt -->
          <div
            v-if="confirmingForgetId === entry.id"
            data-testid="memory-forget-confirm"
            class="space-y-2 rounded-lg border border-amber-400/60 bg-amber-50 p-2.5 dark:border-amber-500/40 dark:bg-amber-950/20"
          >
            <p class="text-[11px] text-amber-800 dark:text-amber-200">
              Forget this Memory Entry? It will be soft-invalidated and excluded from future recall.
            </p>
            <div class="flex items-center gap-2">
              <UButton
                size="xs"
                color="error"
                variant="solid"
                :loading="forgettingId === entry.id"
                @click="handleConfirmForget(entry.id)"
              >
                Confirm forget
              </UButton>
              <UButton
                size="xs"
                color="neutral"
                variant="ghost"
                :disabled="forgettingId === entry.id"
                @click="confirmingForgetId = null"
              >
                Cancel
              </UButton>
            </div>
          </div>
        </li>
      </ul>
    </div>

    <!-- Rolling Summary -->
    <UAlert
      v-if="errorMessage"
      color="error"
      variant="subtle"
      :description="errorMessage"
    />

    <div
      data-testid="rolling-summary-card"
      class="space-y-3 rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-slate-900/60"
    >
      <div class="flex items-start justify-between gap-3">
        <div class="space-y-0.5">
          <div class="flex flex-wrap items-center gap-2">
            <h3 class="text-sm font-semibold text-slate-900 dark:text-slate-100">
              Rolling Summary
            </h3>
            <UBadge
              v-if="chunkLabel"
              color="neutral"
              variant="subtle"
              size="xs"
            >
              {{ chunkLabel }}
            </UBadge>
          </div>
          <p class="text-xs text-slate-500 dark:text-slate-400">
            Updated automatically in the background every 10 completed Turns.
          </p>
        </div>

        <UButton
          size="xs"
          color="neutral"
          variant="soft"
          :loading="loading"
          @click="onRefresh()"
        >
          Refresh
        </UButton>
      </div>

      <div
        v-if="hasSummary"
        data-testid="rolling-summary-text"
        class="max-h-56 overflow-y-auto whitespace-pre-wrap rounded-lg border border-slate-200 bg-white p-3 text-xs leading-relaxed text-slate-800 dark:border-slate-800/80 dark:bg-slate-950/70 dark:text-slate-200"
      >
        {{ summaryText }}
      </div>
      <p
        v-else
        data-testid="rolling-summary-empty"
        class="rounded-lg border border-dashed border-slate-300 bg-white/70 p-3 text-xs text-slate-500 dark:border-slate-800 dark:bg-slate-950/40 dark:text-slate-400"
      >
        No Rolling Summary yet. Purrcy will condense older Turns automatically once 10 Turns complete.
      </p>

      <div
        v-if="formattedUpdatedAt"
        class="text-[11px] text-slate-500"
      >
        Last updated {{ formattedUpdatedAt }}
      </div>

      <div
        v-if="confirmingReset"
        data-testid="rolling-summary-reset-confirm"
        class="space-y-2 rounded-lg border border-amber-400/60 bg-amber-50 p-3 dark:border-amber-500/40 dark:bg-amber-950/20"
      >
        <p class="text-xs text-amber-800 dark:text-amber-200">
          Reset the Rolling Summary? Purrcy will start fresh on the next 10 completed Turns.
        </p>
        <div class="flex items-center gap-2">
          <UButton
            size="xs"
            color="error"
            variant="solid"
            :loading="resetting"
            @click="handleConfirmReset"
          >
            Confirm reset
          </UButton>
          <UButton
            size="xs"
            color="neutral"
            variant="ghost"
            :disabled="resetting"
            @click="confirmingReset = false"
          >
            Cancel
          </UButton>
        </div>
      </div>

      <div
        v-else
        class="flex justify-end"
      >
        <UButton
          size="xs"
          color="error"
          variant="soft"
          :disabled="!hasSummary || loading || resetting"
          @click="confirmingReset = true"
        >
          Reset summary
        </UButton>
      </div>
    </div>
  </div>
</template>
