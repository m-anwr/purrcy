<script setup lang="ts">
import type { ScreenshotPreviewState } from '../composables/useTraceScreenshots'
import type { ToolRunTraceItem } from '../types/generated/types.gen'

withDefaults(
  defineProps<{
    run: ToolRunTraceItem
    screenshotState?: ScreenshotPreviewState
    metaTestId?: string
  }>(),
  {
    screenshotState: undefined,
    metaTestId: 'tool-run-browser-meta',
  },
)

const emit = defineEmits<{
  openLightbox: [url: string, alt: string, caption: string]
}>()
</script>

<template>
  <div
    v-if="run.browser_meta && (run.browser_meta.redacted_url || run.browser_meta.page_title)"
    :data-testid="metaTestId"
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
      v-if="screenshotState?.status === 'loading'"
      class="rounded-lg border border-default bg-muted px-3 py-2 text-[11px] text-muted"
    >
      Loading screenshot…
    </div>
    <button
      v-else-if="screenshotState?.status === 'ready' && screenshotState?.objectUrl"
      type="button"
      data-testid="tool-run-screenshot-thumb-btn"
      class="block overflow-hidden rounded-lg border border-default bg-elevated transition hover:opacity-90"
      @click="emit(
        'openLightbox',
        screenshotState.objectUrl,
        run.browser_meta?.page_title || run.tool_name,
        run.browser_meta?.redacted_url || `${run.screenshot.width}×${run.screenshot.height}`,
      )"
    >
      <img
        data-testid="tool-run-screenshot-thumb"
        :src="screenshotState.objectUrl"
        :alt="run.browser_meta?.page_title || 'Browser screenshot'"
        class="max-h-48 w-full object-contain"
      >
    </button>
    <div
      v-else-if="screenshotState?.status === 'error'"
      class="rounded-lg border border-default bg-muted px-3 py-2 text-[11px] text-error"
    >
      {{ screenshotState.error }}
    </div>
    <div
      v-else
      data-testid="tool-run-screenshot-expired"
      class="rounded-lg border border-dashed border-default bg-muted px-3 py-2 text-[11px] text-muted"
    >
      Screenshot expired
    </div>
  </div>
</template>
