<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useTraceScreenshots } from '../composables/useTraceScreenshots'
import type { ToolRunTraceItem, TurnTraceResponse } from '../types/generated/types.gen'
import {
  formatLatencyMs,
  prettyPrintJson,
  type TraceScreenshotFetchResult,
} from '../utils/tracesClient'

const open = defineModel<boolean>('open', { default: false })

const props = defineProps<{
  turnId: string | null
  fetchTrace: (turnId: string) => Promise<TurnTraceResponse>
  fetchScreenshot?: (toolRunId: string) => Promise<TraceScreenshotFetchResult>
}>()

const {
  states: screenshotStates,
  lightbox,
  ensureLoaded: ensureScreenshotLoaded,
  revokeAll: revokeScreenshots,
  openLightbox,
  closeLightbox,
} = useTraceScreenshots(() => props.fetchScreenshot)

const trace = ref<TurnTraceResponse | null>(null)
const loading = ref(false)
const errorMessage = ref<string | null>(null)
const expandedToolRunIds = ref<Set<string>>(new Set())

const totalTokens = computed(() => {
  const t = trace.value
  if (!t) {
    return null
  }
  if (typeof t.prompt_tokens !== 'number' && typeof t.completion_tokens !== 'number') {
    return null
  }
  return (t.prompt_tokens ?? 0) + (t.completion_tokens ?? 0)
})

const isPruned = computed(() => {
  const t = trace.value
  if (!t) {
    return false
  }
  return (
    t.status !== 'running'
    && t.model_provider === null
    && t.model_id === null
    && t.prompt_tokens === null
    && t.completion_tokens === null
    && t.latency_ms === null
    && t.error_code === null
    && t.error_message === null
    && t.memory_trace === null
    && (t.tool_runs?.length ?? 0) === 0
  )
})

const statusBadgeColor = computed(() => {
  const status = trace.value?.status
  if (status === 'completed') return 'success'
  if (status === 'error') return 'error'
  if (status === 'cancelled') return 'warning'
  return 'neutral'
})

function approvalBadgeColor(status: ToolRunTraceItem['approval_status']) {
  if (status === 'approved') return 'success'
  if (status === 'rejected' || status === 'expired') return 'error'
  return 'neutral'
}

interface RetrievedMemoryTraceItem {
  id?: string
  text: string
  category?: string
  score?: number | null
}

interface ExtractionOperationTrace {
  op: string
  target_id?: string | null
  text?: string | null
  category?: string | null
  reason?: string | null
  skipped_secret?: boolean
}

interface ExtractionTraceBlock {
  status?: 'pending' | 'completed' | 'skipped' | 'error' | string
  reason?: string | null
  candidate_count?: number
  operations?: ExtractionOperationTrace[]
  model?: string | null
  latency_ms?: number | null
  scrubber_redactions?: number
  error?: string | null
}

const memoryTrace = computed(() => {
  const raw = trace.value?.memory_trace
  if (!raw || typeof raw !== 'object') {
    return null
  }
  return raw as Record<string, unknown>
})

const retrievedMemories = computed<RetrievedMemoryTraceItem[]>(() => {
  const raw = memoryTrace.value?.retrieved_memories
  if (!Array.isArray(raw)) {
    return []
  }
  return raw.map((item) => {
    if (typeof item === 'string') {
      return { text: item }
    }
    const rec = item as Record<string, unknown>
    return {
      id: typeof rec.id === 'string' ? rec.id : undefined,
      text: typeof rec.text === 'string' ? rec.text : JSON.stringify(rec),
      category: typeof rec.category === 'string' ? rec.category : undefined,
      score: typeof rec.score === 'number' ? rec.score : null,
    }
  })
})

const extractionTrace = computed<ExtractionTraceBlock | null>(() => {
  const raw = memoryTrace.value?.extraction
  if (!raw || typeof raw !== 'object') {
    return null
  }
  return raw as ExtractionTraceBlock
})

function operationBadgeColor(op: string) {
  const normalized = op.toUpperCase()
  if (normalized === 'ADD') return 'success'
  if (normalized === 'UPDATE') return 'info'
  if (normalized === 'INVALIDATE') return 'warning'
  return 'neutral'
}

function isExpanded(toolRunId: string): boolean {
  return expandedToolRunIds.value.has(toolRunId)
}

function toggleToolRun(run: ToolRunTraceItem): void {
  const next = new Set(expandedToolRunIds.value)
  if (next.has(run.tool_run_id)) {
    next.delete(run.tool_run_id)
  } else {
    next.add(run.tool_run_id)
    if (run.screenshot) {
      void ensureScreenshotLoaded(run)
    }
  }
  expandedToolRunIds.value = next
}

async function loadTrace(): Promise<void> {
  if (!props.turnId) {
    trace.value = null
    errorMessage.value = null
    return
  }
  loading.value = true
  errorMessage.value = null
  try {
    trace.value = await props.fetchTrace(props.turnId)
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Unable to load Turn Trace'
  } finally {
    loading.value = false
  }
}

watch(
  () => [open.value, props.turnId] as const,
  ([isOpen, nextTurnId], prev) => {
    const prevTurnId = prev?.[1]
    if (!isOpen) {
      revokeScreenshots()
    }
    if (nextTurnId !== prevTurnId) {
      revokeScreenshots()
      expandedToolRunIds.value = new Set()
      trace.value = null
    }
    if (isOpen && nextTurnId) {
      void loadTrace()
    }
  },
  { immediate: true },
)
</script>

<template>
  <USlideover
    v-model:open="open"
    title="Turn Trace"
    description="Read-only diagnostic trace for this Turn. Secrets are redacted."
    :ui="{ content: 'w-full max-w-none sm:max-w-lg' }"
  >
    <template #body>
      <div class="space-y-6">
        <div class="flex items-center justify-between gap-2">
          <p class="truncate font-mono text-xs text-muted">
            {{ turnId ?? 'No Turn selected' }}
          </p>
          <UButton
            size="xs"
            color="neutral"
            variant="soft"
            :loading="loading"
            @click="loadTrace"
          >
            Refresh
          </UButton>
        </div>

        <UAlert
          v-if="errorMessage"
          color="error"
          variant="subtle"
          title="Unable to load Turn Trace"
          :description="errorMessage"
        />

        <div
          v-else-if="loading && !trace"
          class="rounded-xl border border-default bg-muted p-4 text-xs text-muted"
        >
          Loading Turn Trace…
        </div>

        <template v-else-if="trace">
          <!-- Model, status & latency summary -->
          <section class="space-y-3 rounded-xl border border-default bg-muted p-4">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-2">
                <UBadge
                  :color="statusBadgeColor"
                  variant="subtle"
                  size="xs"
                >
                  {{ trace.status }}
                </UBadge>
                <UBadge
                  v-if="trace.fallback_used"
                  color="warning"
                  variant="subtle"
                  size="xs"
                >
                  Fallback
                </UBadge>
              </div>
              <span class="font-mono text-xs text-default">
                {{ formatLatencyMs(trace.latency_ms) }}
              </span>
            </div>

            <div
              v-if="isPruned"
              class="rounded-lg border border-default bg-default p-3 text-xs text-muted"
            >
              Diagnostic details for this older Turn were pruned by retention policy.
            </div>

            <dl
              v-else
              class="grid grid-cols-2 gap-3 text-xs"
            >
              <div class="col-span-2 space-y-0.5">
                <dt class="text-muted">
                  Model
                </dt>
                <dd class="break-all font-mono text-highlighted">
                  {{ trace.model_id ?? '—' }}
                </dd>
              </div>

              <div class="space-y-0.5">
                <dt class="text-muted">
                  Provider
                </dt>
                <dd class="font-medium text-default">
                  {{ trace.model_provider ?? '—' }}
                </dd>
              </div>

              <div class="space-y-0.5">
                <dt class="text-muted">
                  Latency
                </dt>
                <dd class="font-mono text-default">
                  {{ formatLatencyMs(trace.latency_ms) }}
                </dd>
              </div>

              <div class="space-y-0.5">
                <dt class="text-muted">
                  Prompt tokens
                </dt>
                <dd class="font-mono text-default">
                  {{ trace.prompt_tokens ?? '—' }}
                </dd>
              </div>

              <div class="space-y-0.5">
                <dt class="text-muted">
                  Completion tokens
                </dt>
                <dd class="font-mono text-default">
                  {{ trace.completion_tokens ?? '—' }}
                </dd>
              </div>

              <div
                v-if="totalTokens !== null"
                class="col-span-2 flex items-center justify-between border-t border-default pt-2"
              >
                <dt class="text-muted">
                  Total tokens
                </dt>
                <dd class="font-mono font-semibold text-highlighted">
                  {{ totalTokens }}
                </dd>
              </div>
            </dl>
          </section>

          <!-- Error details -->
          <UAlert
            v-if="trace.error_code || trace.error_message"
            color="error"
            variant="subtle"
            :title="trace.error_code ?? 'Turn error'"
            :description="trace.error_message ?? 'An error occurred during this Turn.'"
          />

          <!-- Ordered Tool Runs -->
          <section class="space-y-3">
            <div class="flex items-center justify-between">
              <h3 class="text-sm font-semibold text-highlighted">
                Tool Runs
              </h3>
              <span class="text-xs text-muted">
                {{ trace.tool_runs?.length ?? 0 }}
              </span>
            </div>

            <div
              v-if="!trace.tool_runs || trace.tool_runs.length === 0"
              class="rounded-xl border border-default bg-muted p-3 text-xs text-muted"
            >
              No local tools were executed in this Turn.
            </div>

            <ul
              v-else
              class="space-y-2"
            >
              <li
                v-for="run in trace.tool_runs"
                :key="run.tool_run_id"
                class="overflow-hidden rounded-xl border border-default bg-muted"
              >
                <button
                  type="button"
                  data-testid="tool-run-toggle"
                  :aria-expanded="isExpanded(run.tool_run_id)"
                  class="flex w-full items-center justify-between gap-2 px-3 py-2.5 text-left transition-colors hover:bg-elevated"
                  @click="toggleToolRun(run)"
                >
                  <div class="flex min-w-0 flex-col gap-0.5">
                    <div class="flex min-w-0 items-center gap-2">
                      <span class="font-mono text-[11px] text-muted">
                        #{{ run.ordinal }}
                      </span>
                      <span class="truncate font-mono text-xs font-semibold text-highlighted">
                        {{ run.tool_name }}
                      </span>
                      <span
                        v-if="run.screenshot"
                        data-testid="tool-run-screenshot-badge"
                        title="Includes screenshot"
                        class="inline-flex shrink-0 items-center rounded bg-elevated px-1.5 py-0.5 text-[10px] text-muted"
                      >
                        📷
                      </span>
                      <UBadge
                        :color="approvalBadgeColor(run.approval_status)"
                        variant="subtle"
                        size="xs"
                      >
                        {{ run.approval_status }}
                      </UBadge>
                      <UBadge
                        v-if="run.truncated"
                        color="warning"
                        variant="subtle"
                        size="xs"
                      >
                        Truncated
                      </UBadge>
                    </div>
                    <p
                      v-if="run.browser_meta?.action_label"
                      data-testid="tool-run-browser-subtitle"
                      class="truncate text-[11px] text-muted"
                    >
                      {{ run.browser_meta.action_label }}
                    </p>
                  </div>

                  <div class="flex shrink-0 items-center gap-2 font-mono text-[11px] text-muted">
                    <span v-if="run.exit_code !== null && run.exit_code !== undefined">
                      exit {{ run.exit_code }}
                    </span>
                    <span>
                      {{ formatLatencyMs(run.duration_ms) }}
                    </span>
                    <span>
                      {{ isExpanded(run.tool_run_id) ? '▾' : '▸' }}
                    </span>
                  </div>
                </button>

                <div
                  v-if="isExpanded(run.tool_run_id)"
                  data-testid="tool-run-details"
                  class="space-y-3 border-t border-default bg-default p-3 text-xs"
                >
                  <div
                    v-if="run.browser_meta && (run.browser_meta.redacted_url || run.browser_meta.page_title)"
                    data-testid="tool-run-browser-meta"
                    class="space-y-0.5 rounded-lg border border-default bg-muted px-2.5 py-2 text-[11px]"
                  >
                    <p
                      v-if="run.browser_meta.page_title"
                      class="font-medium text-highlighted"
                    >
                      {{ run.browser_meta.page_title }}
                    </p>
                    <p
                      v-if="run.browser_meta.redacted_url"
                      class="break-all font-mono text-muted"
                    >
                      {{ run.browser_meta.redacted_url }}
                    </p>
                  </div>

                  <div
                    v-if="run.screenshot"
                    data-testid="tool-run-screenshot-section"
                    class="space-y-1.5"
                  >
                    <p class="text-[11px] font-medium text-muted">
                      Screenshot ({{ run.screenshot.width }}×{{ run.screenshot.height }})
                    </p>
                    <div
                      v-if="screenshotStates[run.tool_run_id]?.status === 'loading'"
                      class="rounded-lg border border-default bg-muted px-3 py-2 text-[11px] text-muted"
                    >
                      Loading screenshot…
                    </div>
                    <button
                      v-else-if="screenshotStates[run.tool_run_id]?.status === 'ready' && screenshotStates[run.tool_run_id]?.objectUrl"
                      type="button"
                      data-testid="tool-run-screenshot-thumb-btn"
                      class="block overflow-hidden rounded-lg border border-default bg-elevated transition hover:opacity-90"
                      @click="openLightbox(
                        screenshotStates[run.tool_run_id]!.objectUrl!,
                        run.browser_meta?.page_title || run.tool_name,
                        run.browser_meta?.redacted_url || `${run.screenshot.width}×${run.screenshot.height}`,
                      )"
                    >
                      <img
                        data-testid="tool-run-screenshot-thumb"
                        :src="screenshotStates[run.tool_run_id]!.objectUrl!"
                        :alt="run.browser_meta?.page_title || 'Browser screenshot'"
                        class="max-h-48 w-full object-contain"
                      >
                    </button>
                    <div
                      v-else-if="screenshotStates[run.tool_run_id]?.status === 'error'"
                      class="rounded-lg border border-default bg-muted px-3 py-2 text-[11px] text-error"
                    >
                      {{ screenshotStates[run.tool_run_id]?.error }}
                    </div>
                    <div
                      v-else
                      data-testid="tool-run-screenshot-expired"
                      class="rounded-lg border border-dashed border-default bg-muted px-3 py-2 text-[11px] text-muted"
                    >
                      Screenshot expired
                    </div>
                  </div>

                  <div class="space-y-1">
                    <p class="text-[11px] font-medium text-muted">
                      Arguments
                    </p>
                    <pre class="max-h-48 overflow-auto rounded-lg border border-default bg-elevated p-2 font-mono text-[11px] text-highlighted">{{ prettyPrintJson(run.args_json) }}</pre>
                  </div>

                  <div class="space-y-1">
                    <p class="text-[11px] font-medium text-muted">
                      Output
                    </p>
                    <pre class="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-default bg-elevated p-2 font-mono text-[11px] text-highlighted">{{ run.output_text || '(empty)' }}</pre>
                  </div>
                </div>
              </li>
            </ul>
          </section>

          <!-- Memory Trace (if populated) -->
          <section
            v-if="memoryTrace"
            data-testid="memory-trace-section"
            class="space-y-3 border-t border-default pt-4"
          >
            <div class="flex items-center justify-between gap-2">
              <h3 class="text-sm font-semibold text-highlighted">
                Memory Trace
              </h3>
              <div class="flex flex-wrap items-center gap-1.5">
                <UBadge
                  :color="memoryTrace.rolling_summary_included ? 'primary' : 'neutral'"
                  variant="subtle"
                  size="xs"
                >
                  {{ memoryTrace.rolling_summary_included ? 'Rolling Summary included' : 'No Rolling Summary' }}
                </UBadge>
                <UBadge
                  v-if="memoryTrace.drain_timed_out"
                  color="warning"
                  variant="subtle"
                  size="xs"
                >
                  Drain capped (1.5s)
                </UBadge>
              </div>
            </div>

            <!-- Tier 1 context counts -->
            <div class="grid grid-cols-2 gap-2 rounded-xl border border-default bg-muted p-3 text-xs">
              <div>
                <p class="text-[11px] text-muted">
                  Tier 1 Turns
                </p>
                <p class="font-mono text-default">
                  {{ memoryTrace.tier1_turn_count ?? '—' }}
                </p>
              </div>
              <div>
                <p class="text-[11px] text-muted">
                  Tier 1 Tokens
                </p>
                <p class="font-mono text-default">
                  {{ memoryTrace.tier1_tokens ?? '—' }} / {{ memoryTrace.tier1_budget_tokens ?? '—' }}
                </p>
              </div>
            </div>

            <!-- Retrieved Memory Entries -->
            <div class="space-y-1.5">
              <div class="flex items-center justify-between">
                <h4 class="text-xs font-medium text-default">
                  Retrieved Memory Entries
                </h4>
                <span class="font-mono text-[11px] text-muted">
                  {{ retrievedMemories.length }}
                </span>
              </div>

              <p
                v-if="retrievedMemories.length === 0"
                class="rounded-lg border border-default bg-muted p-2.5 text-xs text-muted"
              >
                No long-term Memory Entries retrieved for this Turn.
              </p>

              <ul
                v-else
                class="space-y-1.5"
              >
                <li
                  v-for="(item, idx) in retrievedMemories"
                  :key="item.id ?? idx"
                  data-testid="retrieved-memory-item"
                  class="space-y-1 rounded-lg border border-default bg-muted p-2.5 text-xs"
                >
                  <div class="flex items-center justify-between gap-2">
                    <UBadge
                      v-if="item.category"
                      color="neutral"
                      variant="subtle"
                      size="xs"
                    >
                      {{ item.category }}
                    </UBadge>
                    <span
                      v-if="typeof item.score === 'number'"
                      class="font-mono text-[11px] text-primary"
                    >
                      score {{ item.score.toFixed(2) }}
                    </span>
                  </div>
                  <p class="text-default">
                    {{ item.text }}
                  </p>
                </li>
              </ul>
            </div>

            <!-- Background Extraction -->
            <div
              v-if="extractionTrace"
              class="space-y-2"
            >
              <div class="flex items-center justify-between gap-2">
                <h4 class="text-xs font-medium text-default">
                  Memory Extraction
                </h4>
                <div class="flex items-center gap-2 font-mono text-[11px] text-muted">
                  <span v-if="extractionTrace.model">
                    {{ extractionTrace.model }}
                  </span>
                  <span v-if="typeof extractionTrace.latency_ms === 'number'">
                    {{ formatLatencyMs(extractionTrace.latency_ms) }}
                  </span>
                </div>
              </div>

              <div
                v-if="extractionTrace.status === 'pending'"
                data-testid="memory-extraction-pending"
                class="flex items-center justify-between gap-3 rounded-lg border border-default bg-muted p-3 text-xs text-default"
              >
                <span>Extraction in progress…</span>
                <UButton
                  size="xs"
                  color="neutral"
                  variant="soft"
                  data-testid="memory-extraction-refresh"
                  :loading="loading"
                  @click="loadTrace"
                >
                  Refresh
                </UButton>
              </div>

              <div
                v-else-if="extractionTrace.status === 'skipped'"
                class="rounded-lg border border-default bg-muted p-2.5 text-xs text-muted"
              >
                Extraction skipped ({{ extractionTrace.reason ?? 'trivial turn' }}).
              </div>

              <UAlert
                v-else-if="extractionTrace.status === 'error'"
                color="error"
                variant="subtle"
                title="Extraction error"
                :description="extractionTrace.error ?? 'Background extraction failed.'"
              />

              <div
                v-else
                class="space-y-2"
              >
                <UBadge
                  v-if="(extractionTrace.scrubber_redactions ?? 0) > 0"
                  color="warning"
                  variant="subtle"
                  size="xs"
                >
                  {{ extractionTrace.scrubber_redactions }} secret redaction{{ extractionTrace.scrubber_redactions === 1 ? '' : 's' }}
                </UBadge>

                <p
                  v-if="!extractionTrace.operations || extractionTrace.operations.length === 0"
                  class="rounded-lg border border-default bg-muted p-2.5 text-xs text-muted"
                >
                  No memory changes recorded.
                </p>

                <ul
                  v-else
                  class="space-y-1.5"
                >
                  <li
                    v-for="(op, idx) in extractionTrace.operations"
                    :key="`${op.op}-${op.target_id ?? idx}`"
                    data-testid="extraction-op-item"
                    class="space-y-1 rounded-lg border border-default bg-muted p-2.5 text-xs"
                  >
                    <div class="flex flex-wrap items-center gap-1.5">
                      <UBadge
                        :color="operationBadgeColor(op.op)"
                        variant="subtle"
                        size="xs"
                      >
                        {{ op.op }}
                      </UBadge>
                      <UBadge
                        v-if="op.category"
                        color="neutral"
                        variant="subtle"
                        size="xs"
                      >
                        {{ op.category }}
                      </UBadge>
                      <span
                        v-if="op.target_id"
                        class="truncate font-mono text-[10px] text-muted"
                      >
                        {{ op.target_id }}
                      </span>
                    </div>
                    <p
                      v-if="op.text"
                      class="text-default"
                    >
                      {{ op.text }}
                    </p>
                    <p
                      v-if="op.reason"
                      class="text-[11px] text-muted"
                    >
                      {{ op.reason }}
                    </p>
                  </li>
                </ul>
              </div>
            </div>
          </section>
        </template>
      </div>

      <div
        v-if="lightbox"
        data-testid="screenshot-lightbox"
        class="fixed inset-0 z-[100] flex items-center justify-center bg-black/80 p-4"
        @click.self="closeLightbox"
      >
        <div class="relative flex max-h-full max-w-5xl flex-col gap-2 rounded-xl border border-default bg-default p-3 shadow-2xl">
          <div class="flex items-center justify-between gap-4">
            <p class="truncate font-mono text-xs text-muted">
              {{ lightbox.caption }}
            </p>
            <button
              type="button"
              data-testid="screenshot-lightbox-close"
              class="rounded-md border border-default bg-muted px-2 py-1 text-xs font-medium text-default hover:bg-elevated"
              @click="closeLightbox"
            >
              Close
            </button>
          </div>
          <img
            :src="lightbox.url"
            :alt="lightbox.alt"
            class="max-h-[80vh] max-w-full rounded-lg object-contain"
          >
        </div>
      </div>
    </template>
  </USlideover>
</template>
