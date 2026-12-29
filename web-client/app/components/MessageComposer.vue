<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { ComposerAttachment } from '../composables/useAttachments'
import { attachmentIconName, formatAttachmentSize } from '../utils/attachmentsClient'

const props = withDefaults(
  defineProps<{
    modelValue: string
    placeholder?: string
    disabled?: boolean
    canSend?: boolean
    canAttach?: boolean
    activeTurnId?: string | null
    composerImages?: ComposerAttachment[]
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
const photoInputEl = ref<HTMLInputElement | null>(null)
const fileInputEl = ref<HTMLInputElement | null>(null)
const cameraInputEl = ref<HTMLInputElement | null>(null)
const attachContainerEl = ref<HTMLElement | null>(null)
const dragActive = ref(false)
const attachMenuOpen = ref(false)
const isTouchDevice = ref(false)

const hasUploadingAttachment = computed(() =>
  props.composerImages.some(item => item.status === 'uploading'),
)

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

watch(
  () => props.canAttach,
  (allowed) => {
    if (!allowed) {
      attachMenuOpen.value = false
    }
  },
)

function isTouchPointer(): boolean {
  return typeof window !== 'undefined' && Boolean(window.matchMedia?.('(pointer: coarse)').matches)
}

function updatePointerType(): void {
  isTouchDevice.value = isTouchPointer()
}

function onDocumentPointerDown(event: PointerEvent): void {
  if (!attachMenuOpen.value || isTouchDevice.value) {
    return
  }
  const target = event.target as Node | null
  if (target && attachContainerEl.value?.contains(target)) {
    return
  }
  attachMenuOpen.value = false
}

function onDocumentKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && attachMenuOpen.value) {
    attachMenuOpen.value = false
  }
}

let pointerMediaQuery: MediaQueryList | null = null

onMounted(() => {
  resizeTextarea()
  updatePointerType()
  if (typeof window !== 'undefined' && window.matchMedia) {
    pointerMediaQuery = window.matchMedia('(pointer: coarse)')
    pointerMediaQuery.addEventListener?.('change', updatePointerType)
  }
  document.addEventListener('pointerdown', onDocumentPointerDown)
  document.addEventListener('keydown', onDocumentKeydown)
})

onBeforeUnmount(() => {
  pointerMediaQuery?.removeEventListener?.('change', updatePointerType)
  document.removeEventListener('pointerdown', onDocumentPointerDown)
  document.removeEventListener('keydown', onDocumentKeydown)
})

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

function toggleAttachMenu(): void {
  if (!props.canAttach) {
    return
  }
  attachMenuOpen.value = !attachMenuOpen.value
}

function triggerPhotoPicker(): void {
  attachMenuOpen.value = false
  photoInputEl.value?.click()
}

function triggerFilePicker(): void {
  attachMenuOpen.value = false
  fileInputEl.value?.click()
}

function triggerCameraPicker(): void {
  attachMenuOpen.value = false
  cameraInputEl.value?.click()
}

function focus(): void {
  const el = textareaEl.value
  if (!el) return
  el.focus()
  const end = el.value.length
  el.setSelectionRange(end, end)
  resizeTextarea()
}

defineExpose({ focus })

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
      <template
        v-for="item in composerImages"
        :key="item.key"
      >
        <div
          v-if="item.kind === 'image' && item.previewUrl"
          data-testid="composer-image"
          class="relative size-14 overflow-hidden rounded-lg border border-default"
          :class="item.status === 'error' ? 'border-error' : ''"
          :title="item.error ?? item.filename"
        >
          <img
            :src="item.previewUrl"
            :alt="item.filename || 'Attachment preview'"
            class="size-full object-cover"
            :class="item.status === 'uploading' ? 'opacity-50' : ''"
          >
          <div
            v-if="item.status === 'uploading'"
            class="pointer-events-none absolute inset-0 flex items-center justify-center bg-black/25 text-white"
            aria-label="Uploading attachment"
          >
            <UIcon
              name="i-lucide-loader-circle"
              class="size-5 animate-spin"
            />
          </div>
          <button
            type="button"
            class="absolute right-0.5 top-0.5 flex size-5 items-center justify-center rounded-full bg-black/70 text-xs text-white"
            aria-label="Remove attachment"
            @click="emit('removeImage', item.key)"
          >
            ×
          </button>
        </div>
        <div
          v-else
          data-testid="composer-file-chip"
          class="relative flex h-14 max-w-[13rem] items-center gap-2 rounded-lg border border-default bg-elevated/70 pl-2.5 pr-7"
          :class="[
            item.status === 'error' ? 'border-error' : '',
            item.status === 'uploading' ? 'opacity-60' : '',
          ]"
          :title="item.error ?? item.filename"
        >
          <UIcon
            :name="attachmentIconName(item.filename, item.mimeType)"
            class="size-4 shrink-0 text-primary"
          />
          <div class="min-w-0 flex-1">
            <p class="truncate text-xs font-medium text-highlighted">
              {{ item.filename }}
            </p>
            <p class="text-[10px] text-muted">
              {{ item.status === 'uploading' ? 'Uploading…' : item.status === 'error' ? 'Failed' : formatAttachmentSize(item.byteSize) }}
            </p>
          </div>
          <button
            type="button"
            class="absolute right-1 top-1 flex size-5 items-center justify-center rounded-full bg-black/70 text-xs text-white"
            aria-label="Remove attachment"
            @click="emit('removeImage', item.key)"
          >
            ×
          </button>
        </div>
      </template>
      <p
        v-if="composerNotice"
        class="text-xs text-warning"
      >
        {{ composerNotice }}
      </p>
    </div>

    <div class="flex items-end gap-1.5">
      <div
        ref="attachContainerEl"
        class="relative shrink-0"
      >
        <input
          ref="photoInputEl"
          type="file"
          class="hidden"
          multiple
          accept="image/*"
          data-testid="composer-photo-input"
          @change="onFileInputChange"
        >
        <input
          ref="fileInputEl"
          type="file"
          class="hidden"
          multiple
          data-testid="composer-file-input"
          @change="onFileInputChange"
        >
        <input
          ref="cameraInputEl"
          type="file"
          class="hidden"
          accept="image/*"
          capture="environment"
          data-testid="composer-camera-input"
          @change="onFileInputChange"
        >

        <button
          type="button"
          class="flex size-10 shrink-0 items-center justify-center rounded-full text-muted transition hover:bg-elevated hover:text-highlighted disabled:pointer-events-none disabled:opacity-40"
          :class="attachMenuOpen ? 'bg-elevated text-highlighted' : ''"
          aria-label="Add attachment"
          aria-haspopup="menu"
          :aria-expanded="attachMenuOpen"
          data-testid="composer-attach-btn"
          :disabled="!canAttach"
          @click="toggleAttachMenu"
        >
          <UIcon
            name="i-lucide-plus"
            class="size-5 transition-transform"
            :class="attachMenuOpen ? 'rotate-45' : ''"
          />
        </button>

        <!-- Desktop compact popover -->
        <div
          v-if="attachMenuOpen && !isTouchDevice"
          role="menu"
          data-testid="attach-popover"
          class="absolute bottom-full left-0 z-30 mb-2 w-48 rounded-xl border border-default bg-default p-1.5 shadow-lg"
        >
          <button
            type="button"
            role="menuitem"
            data-testid="attach-option-photos"
            class="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-left text-sm text-highlighted transition hover:bg-elevated"
            @click="triggerPhotoPicker"
          >
            <UIcon
              name="i-lucide-image"
              class="size-4 text-muted"
            />
            <span>Photos</span>
          </button>
          <button
            type="button"
            role="menuitem"
            data-testid="attach-option-files"
            class="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-left text-sm text-highlighted transition hover:bg-elevated"
            @click="triggerFilePicker"
          >
            <UIcon
              name="i-lucide-paperclip"
              class="size-4 text-muted"
            />
            <span>Files</span>
          </button>
        </div>

        <!-- Mobile bottom sheet -->
        <Teleport to="body">
          <div
            v-if="attachMenuOpen && isTouchDevice"
            data-testid="attach-sheet-backdrop"
            class="fixed inset-0 z-50 flex items-end bg-black/50 backdrop-blur-[1px]"
            @click.self="attachMenuOpen = false"
          >
            <div
              role="menu"
              data-testid="attach-sheet"
              class="w-full rounded-t-2xl border-t border-default bg-default px-4 pt-3 shadow-2xl"
              style="padding-bottom: max(1rem, env(safe-area-inset-bottom))"
            >
              <div class="mx-auto mb-3 h-1 w-10 rounded-full bg-muted/40" />
              <div class="flex flex-col gap-1">
                <button
                  type="button"
                  role="menuitem"
                  data-testid="attach-option-photos"
                  class="flex w-full items-center gap-3 rounded-xl px-3 py-3 text-left text-base font-medium text-highlighted active:bg-elevated"
                  @click="triggerPhotoPicker"
                >
                  <UIcon
                    name="i-lucide-image"
                    class="size-5 text-primary"
                  />
                  <span>Photos</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  data-testid="attach-option-files"
                  class="flex w-full items-center gap-3 rounded-xl px-3 py-3 text-left text-base font-medium text-highlighted active:bg-elevated"
                  @click="triggerFilePicker"
                >
                  <UIcon
                    name="i-lucide-paperclip"
                    class="size-5 text-primary"
                  />
                  <span>Files</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  data-testid="attach-option-camera"
                  class="flex w-full items-center gap-3 rounded-xl px-3 py-3 text-left text-base font-medium text-highlighted active:bg-elevated"
                  @click="triggerCameraPicker"
                >
                  <UIcon
                    name="i-lucide-camera"
                    class="size-5 text-primary"
                  />
                  <span>Take photo</span>
                </button>
              </div>
            </div>
          </div>
        </Teleport>
      </div>

      <textarea
        ref="textareaEl"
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
        :aria-label="hasUploadingAttachment ? 'Uploading attachment' : 'Send'"
        data-testid="composer-send-button"
        :disabled="!canSend || disabled"
      >
        <UIcon
          :name="hasUploadingAttachment ? 'i-lucide-loader-circle' : 'i-lucide-arrow-up'"
          class="size-5"
          :class="hasUploadingAttachment ? 'animate-spin' : ''"
        />
      </button>
    </div>
  </form>
</template>
