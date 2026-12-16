<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useTraceScreenshots } from '../composables/useTraceScreenshots'
import type {
  BackgroundTaskTraceResponse,
  ToolRunTraceItem,
} from '../types/generated/types.gen'
import {
  formatLatencyMs,
  prettyPrintJson,
  type TraceScreenshotFetchResult,
} from '../utils/tracesClient'

const open = defineModel<boolean>('open', { default: false })

const props = defineProps<{
  taskId: string | null
  fetchTrace: (taskId: string) => Promise<BackgroundTaskTraceResponse>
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

const emit = defineEmits<{
  cancelTask: [taskId: string]
}>()

const trace = ref<BackgroundTaskTraceResponse | null>(null)
const loading = ref(false)
const errorMessage = ref<string | null>(null)
const expandedToolRunIds = ref<Set<string>>(new Set())

const isActive = computed(
  () => trace.value?.status === 'running' || trace.value?.status === 'awaiting_approval',
)

const statusBadgeColor = computed(() => {
  const status = trace.value?.status
  if (status === 'completed') return 'success'
  if (status === 'failed' || status === 'timed_out') return 'error'
  if (status === 'cancelled' || status === 'interrupted' || status === 'awaiting_approval') {
    return 'warning'
  }
  return 'primary'
})

function approvalBadgeColor(status: ToolRunTraceItem['approval_status']) {
  if (status === 'approved') return 'success'
  if (status === 'rejected' || status === 'expired') return 'error'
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
  if (!props.taskId) {
    trace.value = null
    errorMessage.value = null
    return
  }
  loading.value = true
  errorMessage.value = null
  try {
    trace.value = await props.fetchTrace(props.taskId)
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Unable to load Background Task trace'
  } finally {
    loading.value = false
  }
}

watch(
  () => [open.value, props.taskId] as const,
  ([isOpen, nextTaskId], prev) => {
    const prevTaskId = prev?.[1]
    if (!isOpen) {
      revokeScreenshots()
    }
    if (nextTaskId !== prevTaskId) {
      revokeScreenshots()
      expandedToolRunIds.value = new Set()
      trace.value = null
    }
    if (isOpen && nextTaskId) {
      void loadTrace()
    }
  },
  { immediate: true },
)
</script>

<template>
  <USlideover
    v-model:open="open"
    title="Background Task Trace"
    description="Sanitized diagnostic trace for this Background Task. Secrets are redacted."
    :ui="{ content: 'w-full max-w-none sm:max-w-lg' }"
  >
    <template #body>
      <div class="space-y-6">
        <div class="flex items-center justify-between gap-2">
          <p class="truncate font-mono text-xs text-muted">
            {{ taskId ?? 'No Background Task selected' }}
          </p>
          <div class="flex items-center gap-2">
            <UButton
              v-if="trace && isActive"
              size="xs"
              color="error"
              variant="soft"
              data-testid="bg-trace-cancel-btn"
              @click="emit('cancelTask', trace.task_id)"
            >
              Cancel task
            </UButton>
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
        </div>

        <UAlert
          v-if="errorMessage"
          color="error"
          variant="subtle"
          title="Unable to load Background Task trace"
          :description="errorMessage"
        />

        <div
          v-else-if="loading && !trace"
          class="rounded-xl border border-default bg-muted p-4 text-xs text-muted"
        >
          Loading Background Task trace…
        </div>

        <template v-else-if="trace">
          <!-- Summary -->
          <section class="space-y-3 rounded-xl border border-default bg-muted p-4">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <h3 class="m-0 text-sm font-semibold text-highlighted">
                {{ trace.title }}
              </h3>
              <div class="flex items-center gap-1.5">
                <UBadge
                  color="neutral"
                  variant="subtle"
                  size="xs"
                >
                  {{ trace.kind }}
                </UBadge>
                <UBadge
                  :color="statusBadgeColor"
                  variant="subtle"
                  size="xs"
                >
                  {{ trace.status }}
                </UBadge>
              </div>
            </div>

            <div class="space-y-1">
              <p class="text-[11px] font-medium text-muted">
                {{ trace.kind === 'shell' ? 'Command' : 'Brief' }}
              </p>
              <pre class="max-h-36 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-default bg-default p-2 font-mono text-[11px] text-highlighted">{{ trace.brief_or_command }}</pre>
            </div>

            <dl class="grid grid-cols-2 gap-3 text-xs">
              <div v-if="trace.working_dir" class="col-span-2 space-y-0.5">
                <dt class="text-muted">
                  Working directory
                </dt>
                <dd class="break-all font-mono text-default">
                  {{ trace.working_dir }}
                </dd>
              </div>
              <div v-if="trace.model_used" class="space-y-0.5">
                <dt class="text-muted">
                  Model
                </dt>
                <dd class="break-all font-mono text-default">
                  {{ trace.model_used }}
                </dd>
              </div>
              <div v-if="trace.exit_code !== null && trace.exit_code !== undefined" class="space-y-0.5">
                <dt class="text-muted">
                  Exit code
                </dt>
                <dd class="font-mono text-default">
                  {{ trace.exit_code }}
                </dd>
              </div>
              <div class="space-y-0.5">
                <dt class="text-muted">
                  Started
                </dt>
                <dd class="font-mono text-[11px] text-default">
                  {{ trace.started_at ?? trace.created_at }}
                </dd>
              </div>
              <div class="space-y-0.5">
                <dt class="text-muted">
                  Completed
                </dt>
                <dd class="font-mono text-[11px] text-default">
                  {{ trace.completed_at ?? 'In progress' }}
                </dd>
              </div>
            </dl>
          </section>

          <UAlert
            v-if="trace.error_message"
            color="error"
            variant="subtle"
            title="Task error"
            :description="trace.error_message"
          />

          <!-- Captured output -->
          <section class="space-y-2">
            <h3 class="text-sm font-semibold text-highlighted">
              Captured Output
            </h3>
            <pre class="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-xl border border-default bg-muted p-3 font-mono text-[11px] text-highlighted">{{ trace.output_text || trace.progress_preview || '(no output yet)' }}</pre>
          </section>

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
              No Tool Runs recorded for this task.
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
                  data-testid="bg-tool-run-toggle"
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
                      data-testid="bg-tool-run-browser-subtitle"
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
                  class="space-y-3 border-t border-default bg-default p-3 text-xs"
                >
                  <div
                    v-if="run.browser_meta && (run.browser_meta.redacted_url || run.browser_meta.page_title)"
                    data-testid="bg-tool-run-browser-meta"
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
