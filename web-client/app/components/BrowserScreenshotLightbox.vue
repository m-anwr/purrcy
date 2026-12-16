<script setup lang="ts">
import type { ScreenshotLightboxState } from '../composables/useTraceScreenshots'

defineProps<{
  lightbox: ScreenshotLightboxState | null
}>()

const emit = defineEmits<{
  close: []
}>()
</script>

<template>
  <div
    v-if="lightbox"
    data-testid="screenshot-lightbox"
    class="fixed inset-0 z-[100] flex items-center justify-center bg-black/80 p-4"
    @click.self="emit('close')"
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
          @click="emit('close')"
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
