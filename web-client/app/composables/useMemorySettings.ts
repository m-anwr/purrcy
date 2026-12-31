import { ref, type ComputedRef, type Ref } from 'vue'
import type {
  MemoryEntryItem,
  MemoryUpdateRequest,
  RollingSummaryResponse,
} from '../types/generated/types.gen'
import type { HostHttpClient } from '../utils/hostHttpClient'
import type { MemoryCategory } from '../utils/memoryClient'

export interface MemoryFilterInput {
  q: string
  category: MemoryCategory | 'all'
  includeInvalidated: boolean
}

export interface UseMemorySettingsOptions {
  isPaired: ComputedRef<boolean>
  hostApi: HostHttpClient
}

export function useMemorySettings(options: UseMemorySettingsOptions) {
  const rollingSummary = ref<RollingSummaryResponse | null>(null)
  const loadingSummary = ref(false)
  const resettingSummary = ref(false)
  const summaryErrorMessage = ref<string | null>(null)

  const memories = ref<MemoryEntryItem[]>([])
  const memoriesTotal = ref(0)
  const loadingMemories = ref(false)
  const loadingMoreMemories = ref(false)
  const memoriesErrorMessage = ref<string | null>(null)
  const searchQuery = ref('')
  const category = ref<MemoryCategory | 'all'>('all')
  const showInvalidated = ref(false)

  async function loadMemories(filters?: MemoryFilterInput) {
    if (!options.isPaired.value) {
      memories.value = []
      memoriesTotal.value = 0
      return
    }
    if (filters) {
      searchQuery.value = filters.q
      category.value = filters.category
      showInvalidated.value = filters.includeInvalidated
    }
    loadingMemories.value = true
    memoriesErrorMessage.value = null
    try {
      const response = await options.hostApi.listMemories({
        q: searchQuery.value,
        category: category.value,
        includeInvalidated: showInvalidated.value,
      })
      memories.value = response.entries
      memoriesTotal.value = response.total
    }
    catch (err) {
      memoriesErrorMessage.value = err instanceof Error ? err.message : 'Unable to load Memory Entries'
    }
    finally {
      loadingMemories.value = false
    }
  }

  async function loadMoreMemories() {
    if (
      !options.isPaired.value
      || loadingMemories.value
      || loadingMoreMemories.value
      || memories.value.length >= memoriesTotal.value
    ) {
      return
    }
    loadingMoreMemories.value = true
    memoriesErrorMessage.value = null
    try {
      const response = await options.hostApi.listMemories({
        q: searchQuery.value,
        category: category.value,
        includeInvalidated: showInvalidated.value,
        offset: memories.value.length,
      })
      const seenIds = new Set(memories.value.map(entry => entry.id))
      const appended = response.entries.filter(entry => !seenIds.has(entry.id))
      memories.value = [...memories.value, ...appended]
      memoriesTotal.value = response.total
    }
    catch (err) {
      memoriesErrorMessage.value = err instanceof Error ? err.message : 'Unable to load more Memory Entries'
    }
    finally {
      loadingMoreMemories.value = false
    }
  }

  async function updateMemoryEntry(memoryId: string, body: MemoryUpdateRequest) {
    if (!options.isPaired.value) {
      return
    }
    memoriesErrorMessage.value = null
    try {
      await options.hostApi.updateMemory(memoryId, body)
      await loadMemories()
    }
    catch (err) {
      memoriesErrorMessage.value = err instanceof Error ? err.message : 'Unable to update Memory Entry'
      throw err
    }
  }

  async function forgetMemoryEntry(memoryId: string) {
    if (!options.isPaired.value) {
      return
    }
    memoriesErrorMessage.value = null
    try {
      await options.hostApi.deleteMemory(memoryId)
      await loadMemories()
    }
    catch (err) {
      memoriesErrorMessage.value = err instanceof Error ? err.message : 'Unable to forget Memory Entry'
      throw err
    }
  }

  async function loadRollingSummary() {
    if (!options.isPaired.value) {
      rollingSummary.value = null
      return
    }
    loadingSummary.value = true
    summaryErrorMessage.value = null
    try {
      rollingSummary.value = await options.hostApi.getRollingSummary()
    }
    catch (err) {
      summaryErrorMessage.value = err instanceof Error ? err.message : 'Unable to load Rolling Summary'
    }
    finally {
      loadingSummary.value = false
    }
  }

  async function resetSummary() {
    if (!options.isPaired.value) {
      return
    }
    resettingSummary.value = true
    summaryErrorMessage.value = null
    try {
      rollingSummary.value = await options.hostApi.resetRollingSummary()
    }
    catch (err) {
      summaryErrorMessage.value = err instanceof Error ? err.message : 'Unable to reset Rolling Summary'
      throw err
    }
    finally {
      resettingSummary.value = false
    }
  }

  async function loadAll() {
    await Promise.all([loadRollingSummary(), loadMemories()])
  }

  return {
    rollingSummary,
    loadingSummary,
    resettingSummary,
    summaryErrorMessage,
    memories,
    memoriesTotal,
    loadingMemories,
    loadingMoreMemories,
    memoriesErrorMessage,
    loadMemories,
    loadMoreMemories,
    updateMemoryEntry,
    forgetMemoryEntry,
    loadRollingSummary,
    resetSummary,
    loadAll,
  }
}

export type UseMemorySettingsReturn = ReturnType<typeof useMemorySettings>
export type MemoryRefType = Ref<MemoryEntryItem[]>
