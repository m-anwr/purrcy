<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'

const props = defineProps<{
  load: () => Promise<Blob | null>
  width: number
  height: number
  alt?: string
}>()

const emit = defineEmits<{ open: [url: string] }>()

const url = ref<string | null>(null)
const failed = ref(false)

onMounted(async () => {
  try {
    const blob = await props.load()
    if (blob) {
      url.value = URL.createObjectURL(blob)
    } else {
      failed.value = true
    }
  } catch {
    failed.value = true
  }
})

onBeforeUnmount(() => {
  if (url.value) URL.revokeObjectURL(url.value)
})
</script>

<template>
  <button
    type="button"
    data-testid="attachment-thumb"
    class="block overflow-hidden rounded-lg border border-default bg-muted focus:outline-none focus-visible:ring-2 focus-visible:ring-primary"
    :style="{ aspectRatio: `${width} / ${height}`, width: '8rem', maxWidth: '100%' }"
    :aria-label="alt ?? 'Open image'"
    :disabled="!url"
    @click="url && emit('open', url)"
  >
    <img
      v-if="url"
      :src="url"
      :alt="alt ?? 'Attached image'"
      class="size-full object-cover"
    >
    <span
      v-else
      class="flex size-full items-center justify-center text-[11px] text-muted"
    >
      {{ failed ? 'Image unavailable' : 'Loading…' }}
    </span>
  </button>
</template>
