<script setup lang="ts">
import { computed, ref } from 'vue'
import { attachmentIconName, formatAttachmentSize } from '../utils/attachmentsClient'

const props = withDefaults(
  defineProps<{
    filename: string
    mimeType?: string
    byteSize?: number
    load: () => Promise<Blob | null>
    deletable?: boolean
    deleting?: boolean
    tone?: 'user' | 'assistant'
  }>(),
  {
    mimeType: 'application/octet-stream',
    byteSize: 0,
    deletable: false,
    deleting: false,
    tone: 'assistant',
  },
)

const emit = defineEmits<{
  delete: []
}>()

const downloading = ref(false)
const downloadFailed = ref(false)

const iconName = computed(() => attachmentIconName(props.filename, props.mimeType))
const formattedSize = computed(() => (props.byteSize > 0 ? formatAttachmentSize(props.byteSize) : ''))

async function handleDownload(): Promise<void> {
  if (downloading.value) return
  downloading.value = true
  downloadFailed.value = false
  try {
    const blob = await props.load()
    if (!blob) {
      downloadFailed.value = true
      return
    }
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = props.filename || 'attachment'
    document.body.appendChild(link)
    link.click()
    link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
  catch {
    downloadFailed.value = true
  }
  finally {
    downloading.value = false
  }
}
</script>

<template>
  <div
    data-testid="attachment-file-card"
    class="relative inline-flex max-w-[16rem] items-center gap-2 rounded-xl border px-2.5 py-2 text-left transition"
    :class="
      tone === 'user'
        ? 'border-white/25 bg-white/15 text-inverted'
        : 'border-default bg-elevated/70 text-highlighted'
    "
  >
    <button
      type="button"
      data-testid="attachment-file-download"
      class="flex min-w-0 flex-1 items-center gap-2 text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-primary disabled:opacity-60"
      :disabled="downloading"
      :title="`Download ${filename}`"
      @click.stop="handleDownload"
    >
      <UIcon
        :name="downloading ? 'i-lucide-loader-circle' : iconName"
        class="size-4 shrink-0"
        :class="downloading ? 'animate-spin' : ''"
      />
      <span class="min-w-0 flex-1">
        <span class="block truncate text-xs font-medium leading-tight">
          {{ filename }}
        </span>
        <span
          class="block text-[10px] leading-tight"
          :class="tone === 'user' ? 'opacity-80' : 'text-muted'"
        >
          {{ downloadFailed ? 'Download failed' : formattedSize || 'File' }}
        </span>
      </span>
    </button>
    <button
      v-if="deletable"
      type="button"
      data-testid="attachment-delete-btn"
      aria-label="Delete attachment"
      :disabled="deleting"
      class="flex size-5 shrink-0 items-center justify-center rounded-full bg-black/60 text-xs text-white transition hover:bg-black/80 focus:outline-none focus-visible:ring-2 focus-visible:ring-primary disabled:opacity-50"
      @click.stop="emit('delete')"
    >
      ×
    </button>
  </div>
</template>
