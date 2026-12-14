<script setup lang="ts">
import { computed, ref } from 'vue'
import type { RollingSummaryResponse } from '../types/generated/types.gen'

const props = defineProps<{
  summary: RollingSummaryResponse | null
  loading: boolean
  resetting: boolean
  errorMessage: string | null
  onRefresh: () => Promise<void>
  onReset: () => Promise<void>
}>()

const confirmingReset = ref(false)

const summaryText = computed(() => props.summary?.summary_text.trim() ?? '')
const hasSummary = computed(() => summaryText.value.length > 0)

const chunkLabel = computed(() => {
  const count = props.summary?.chunk_count ?? 0
  if (count <= 0) {
    return null
  }
  return count === 1 ? '1 chunk' : `${count} chunks`
})

const formattedUpdatedAt = computed(() => {
  const raw = props.summary?.updated_at
  if (!raw) {
    return null
  }
  const parsed = new Date(raw)
  if (Number.isNaN(parsed.getTime())) {
    return raw
  }
  return parsed.toLocaleString()
})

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
  <div class="space-y-3">
    <UAlert
      v-if="errorMessage"
      color="error"
      variant="subtle"
      :description="errorMessage"
    />

    <div
      data-testid="rolling-summary-card"
      class="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4"
    >
      <div class="flex items-start justify-between gap-3">
        <div class="space-y-0.5">
          <div class="flex flex-wrap items-center gap-2">
            <h3 class="text-sm font-semibold text-slate-100">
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
          <p class="text-xs text-slate-400">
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
        class="max-h-56 overflow-y-auto whitespace-pre-wrap rounded-lg border border-slate-800/80 bg-slate-950/70 p-3 text-xs leading-relaxed text-slate-200"
      >
        {{ summaryText }}
      </div>
      <p
        v-else
        data-testid="rolling-summary-empty"
        class="rounded-lg border border-dashed border-slate-800 bg-slate-950/40 p-3 text-xs text-slate-400"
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
        class="space-y-2 rounded-lg border border-amber-500/40 bg-amber-950/20 p-3"
      >
        <p class="text-xs text-amber-200">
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
