<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { ToolRunTraceItem, TurnTraceResponse } from '../types/generated/types.gen'
import { formatLatencyMs, prettyPrintJson } from '../utils/tracesClient'

const open = defineModel<boolean>('open', { default: false })

const props = defineProps<{
  turnId: string | null
  fetchTrace: (turnId: string) => Promise<TurnTraceResponse>
}>()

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

function isExpanded(toolRunId: string): boolean {
  return expandedToolRunIds.value.has(toolRunId)
}

function toggleToolRun(toolRunId: string): void {
  const next = new Set(expandedToolRunIds.value)
  if (next.has(toolRunId)) {
    next.delete(toolRunId)
  } else {
    next.add(toolRunId)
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
    if (nextTurnId !== prevTurnId) {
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
          <p class="truncate font-mono text-xs text-slate-400">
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
          class="rounded-xl border border-slate-800 bg-slate-900/50 p-4 text-xs text-slate-400"
        >
          Loading Turn Trace…
        </div>

        <template v-else-if="trace">
          <!-- Model, status & latency summary -->
          <section class="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4">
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
              <span class="font-mono text-xs text-slate-300">
                {{ formatLatencyMs(trace.latency_ms) }}
              </span>
            </div>

            <div
              v-if="isPruned"
              class="rounded-lg border border-slate-800/80 bg-slate-950/60 p-3 text-xs text-slate-400"
            >
              Diagnostic details for this older Turn were pruned by retention policy.
            </div>

            <dl
              v-else
              class="grid grid-cols-2 gap-3 text-xs"
            >
              <div class="col-span-2 space-y-0.5">
                <dt class="text-slate-400">
                  Model
                </dt>
                <dd class="break-all font-mono text-slate-100">
                  {{ trace.model_id ?? '—' }}
                </dd>
              </div>

              <div class="space-y-0.5">
                <dt class="text-slate-400">
                  Provider
                </dt>
                <dd class="font-medium text-slate-200">
                  {{ trace.model_provider ?? '—' }}
                </dd>
              </div>

              <div class="space-y-0.5">
                <dt class="text-slate-400">
                  Latency
                </dt>
                <dd class="font-mono text-slate-200">
                  {{ formatLatencyMs(trace.latency_ms) }}
                </dd>
              </div>

              <div class="space-y-0.5">
                <dt class="text-slate-400">
                  Prompt tokens
                </dt>
                <dd class="font-mono text-slate-200">
                  {{ trace.prompt_tokens ?? '—' }}
                </dd>
              </div>

              <div class="space-y-0.5">
                <dt class="text-slate-400">
                  Completion tokens
                </dt>
                <dd class="font-mono text-slate-200">
                  {{ trace.completion_tokens ?? '—' }}
                </dd>
              </div>

              <div
                v-if="totalTokens !== null"
                class="col-span-2 flex items-center justify-between border-t border-slate-800/80 pt-2"
              >
                <dt class="text-slate-400">
                  Total tokens
                </dt>
                <dd class="font-mono font-semibold text-slate-100">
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
              <h3 class="text-sm font-semibold text-slate-100">
                Tool Runs
              </h3>
              <span class="text-xs text-slate-400">
                {{ trace.tool_runs?.length ?? 0 }}
              </span>
            </div>

            <div
              v-if="!trace.tool_runs || trace.tool_runs.length === 0"
              class="rounded-xl border border-slate-800/80 bg-slate-900/40 p-3 text-xs text-slate-400"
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
                class="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/60"
              >
                <button
                  type="button"
                  data-testid="tool-run-toggle"
                  :aria-expanded="isExpanded(run.tool_run_id)"
                  class="flex w-full items-center justify-between gap-2 px-3 py-2.5 text-left transition-colors hover:bg-slate-800/50"
                  @click="toggleToolRun(run.tool_run_id)"
                >
                  <div class="flex min-w-0 items-center gap-2">
                    <span class="font-mono text-[11px] text-slate-500">
                      #{{ run.ordinal }}
                    </span>
                    <span class="truncate font-mono text-xs font-semibold text-slate-100">
                      {{ run.tool_name }}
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

                  <div class="flex shrink-0 items-center gap-2 font-mono text-[11px] text-slate-400">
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
                  class="space-y-3 border-t border-slate-800 bg-slate-950/60 p-3 text-xs"
                >
                  <div class="space-y-1">
                    <p class="text-[11px] font-medium text-slate-400">
                      Arguments
                    </p>
                    <pre class="max-h-48 overflow-auto rounded-lg border border-slate-800/80 bg-slate-950 p-2 font-mono text-[11px] text-slate-200">{{ prettyPrintJson(run.args_json) }}</pre>
                  </div>

                  <div class="space-y-1">
                    <p class="text-[11px] font-medium text-slate-400">
                      Output
                    </p>
                    <pre class="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-slate-800/80 bg-slate-950 p-2 font-mono text-[11px] text-slate-200">{{ run.output_text || '(empty)' }}</pre>
                  </div>
                </div>
              </li>
            </ul>
          </section>

          <!-- Memory Trace (if populated) -->
          <section
            v-if="trace.memory_trace"
            class="space-y-2 border-t border-slate-800 pt-4"
          >
            <h3 class="text-sm font-semibold text-slate-100">
              Memory Trace
            </h3>
            <pre class="max-h-56 overflow-auto rounded-lg border border-slate-800/80 bg-slate-950 p-3 font-mono text-[11px] text-slate-200">{{ JSON.stringify(trace.memory_trace, null, 2) }}</pre>
          </section>
        </template>
      </div>
    </template>
  </USlideover>
</template>
