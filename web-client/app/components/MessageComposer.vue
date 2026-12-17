<script setup lang="ts">
import { nextTick, onMounted, ref, watch } from 'vue'
import type { ComposerImage } from '../composables/useAttachments'
import { ACCEPTED_IMAGE_TYPES } from '../utils/attachmentsClient'

const props = withDefaults(
  defineProps<{
    modelValue: string
    placeholder?: string
    disabled?: boolean
    canSend?: boolean
    canAttach?: boolean
    activeTurnId?: string | null
    composerImages?: ComposerImage[]
    composerNotice?: string | null
  }>(),
  {
    placeholder: 'Message Purrcy…',
    disabled: false,
    canSend: false,
    canAttach: false,
    activeTurnId: null,
    composerImages: () => [],
    composerNotice: null,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: string]
  submit: []
  stop: []
  filesPicked: [files: File[]]
  removeImage: [key: string]
}>()

const textareaEl = ref<HTMLTextAreaElement | null>(null)
const fileInputEl = ref<HTMLInputElement | null>(null)
const dragActive = ref(false)

const MAX_TEXTAREA_HEIGHT = 152

function resizeTextarea(): void {
  const el = textareaEl.value
  if (!el) {
    return
  }
  el.style.height = 'auto'
  const next = Math.min(el.scrollHeight, MAX_TEXTAREA_HEIGHT)
  el.style.height = `${Math.max(next, 24)}px`
  el.style.overflowY = el.scrollHeight > MAX_TEXTAREA_HEIGHT ? 'auto' : 'hidden'
}

watch(
  () => props.modelValue,
  () => {
    void nextTick(resizeTextarea)
  },
)

onMounted(resizeTextarea)

function isTouchPointer(): boolean {
  return typeof window !== 'undefined' && Boolean(window.matchMedia?.('(pointer: coarse)').matches)
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing) {
    return
  }
  if (isTouchPointer()) {
    return
  }
  event.preventDefault()
  if (props.canSend && !props.activeTurnId && !props.disabled) {
    emit('submit')
  }
}

function openFilePicker(): void {
  fileInputEl.value?.click()
}

function onFileInputChange(event: Event): void {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  input.value = ''
  if (files.length) {
    emit('filesPicked', files)
  }
}

function onPaste(event: ClipboardEvent): void {
  const files = Array.from(event.clipboardData?.files ?? [])
  if (files.length) {
    event.preventDefault()
    emit('filesPicked', files)
  }
}

function onDrop(event: DragEvent): void {
  dragActive.value = false
  const files = Array.from(event.dataTransfer?.files ?? [])
  if (files.length) {
    emit('filesPicked', files)
  }
}
</script>

<template>
  <form
    class="flex w-full flex-col gap-2 rounded-2xl border border-default bg-default p-1.5 shadow-sm transition-shadow"
    :class="dragActive ? 'ring-2 ring-primary' : ''"
    data-testid="message-composer"
    @submit.prevent="emit('submit')"
    @paste="onPaste"
    @dragover.prevent="dragActive = true"
    @dragleave="dragActive = false"
    @drop.prevent="onDrop"
  >
    <div
      v-if="composerImages.length || composerNotice"
      class="flex flex-wrap items-center gap-2 px-1 pt-1"
    >
      <div
        v-for="img in composerImages"
        :key="img.key"
        data-testid="composer-image"
        class="relative size-14 overflow-hidden rounded-lg border border-default"
        :class="img.status === 'error' ? 'border-error' : ''"
        :title="img.error ?? undefined"
      >
        <img
          :src="img.previewUrl"
          alt="Attachment preview"
          class="size-full object-cover"
          :class="img.status === 'uploading' ? 'opacity-50' : ''"
        >
        <button
          type="button"
          class="absolute right-0.5 top-0.5 flex size-5 items-center justify-center rounded-full bg-black/70 text-xs text-white"
          aria-label="Remove image"
          @click="emit('removeImage', img.key)"
        >
          ×
        </button>
      </div>
      <p
        v-if="composerNotice"
        class="text-xs text-warning"
      >
        {{ composerNotice }}
      </p>
    </div>

    <div class="flex items-end gap-1.5">
      <input
        ref="fileInputEl"
        type="file"
        class="hidden"
        multiple
        :accept="ACCEPTED_IMAGE_TYPES.join(',')"
        data-testid="composer-file-input"
        @change="onFileInputChange"
      >
      <button
        type="button"
        class="flex size-10 shrink-0 items-center justify-center rounded-full text-muted transition hover:bg-elevated hover:text-highlighted disabled:pointer-events-none disabled:opacity-40"
        aria-label="Attach images"
        :disabled="!canAttach"
        @click="openFilePicker"
      >
        <UIcon
          name="i-lucide-image-plus"
          class="size-5"
        />
      </button>

      <textarea
        :value="props.modelValue"
        data-testid="composer-textarea"
        rows="1"
        class="min-h-6 max-h-[152px] flex-1 resize-none bg-transparent px-1.5 py-2 text-sm leading-6 text-highlighted placeholder:text-muted focus:outline-none disabled:opacity-60"
        :disabled="disabled"
        :placeholder="placeholder"
        @input="emit('update:modelValue', ($event.target as HTMLTextAreaElement).value); resizeTextarea()"
        @keydown="onKeydown"
      />

      <button
        v-if="activeTurnId"
        type="button"
        class="flex size-10 shrink-0 items-center justify-center rounded-full bg-error/15 text-error transition hover:bg-error/25 active:scale-95"
        aria-label="Stop"
        data-testid="composer-stop-button"
        @click="emit('stop')"
      >
        <UIcon
          name="i-lucide-square"
          class="size-4 fill-current"
        />
      </button>
      <button
        v-else
        type="submit"
        class="flex size-10 shrink-0 items-center justify-center rounded-full bg-primary text-inverted shadow-sm transition hover:brightness-105 active:scale-95 disabled:pointer-events-none disabled:opacity-40"
        aria-label="Send"
        data-testid="composer-send-button"
        :disabled="!canSend || disabled"
      >
        <UIcon
          name="i-lucide-arrow-up"
          class="size-5"
        />
      </button>
    </div>
  </form>
</template>
