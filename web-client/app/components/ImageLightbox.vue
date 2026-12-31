<script setup lang="ts">
import type { ImageLightboxState } from '../types/image'

defineProps<{
  lightbox: ImageLightboxState | null
  canDelete?: boolean
  deleting?: boolean
  error?: string | null
}>()

const emit = defineEmits<{
  close: []
  delete: []
}>()
</script>

<template>
  <Teleport to="body">
    <div
      v-if="lightbox"
      data-testid="image-lightbox"
      class="pointer-events-auto fixed inset-0 z-[100] flex items-center justify-center bg-black/80 p-4"
      @click.self="emit('close')"
    >
      <div class="relative flex max-h-full max-w-5xl flex-col gap-2 rounded-xl border border-default bg-default p-3 shadow-2xl">
        <div class="flex items-center justify-between gap-4">
          <p class="truncate font-mono text-xs text-muted">
            {{ lightbox.caption }}
          </p>
          <div class="flex items-center gap-2">
            <a
              :href="lightbox.url"
              :download="lightbox.caption || 'image.jpg'"
              data-testid="image-lightbox-download"
              class="rounded-md border border-default bg-muted px-2 py-1 text-xs font-medium text-default hover:bg-elevated"
            >
              Download
            </a>
            <button
              v-if="canDelete"
              type="button"
              data-testid="image-lightbox-delete"
              aria-label="Delete attachment"
              :disabled="deleting"
              class="rounded-md border border-error/40 bg-error/10 px-2 py-1 text-xs font-medium text-error hover:bg-error/20 disabled:opacity-50"
              @click="emit('delete')"
            >
              {{ deleting ? 'Deleting…' : 'Delete' }}
            </button>
            <button
              type="button"
              data-testid="image-lightbox-close"
              class="rounded-md border border-default bg-muted px-2 py-1 text-xs font-medium text-default hover:bg-elevated"
              @click="emit('close')"
            >
              Close
            </button>
          </div>
        </div>
        <p
          v-if="error"
          role="alert"
          data-testid="image-lightbox-error"
          class="text-xs text-error"
        >
          {{ error }}
        </p>
        <img
          :src="lightbox.url"
          :alt="lightbox.alt"
          class="max-h-[80vh] max-w-full rounded-lg object-contain"
        >
      </div>
    </div>
  </Teleport>
</template>
