<script setup lang="ts">
import { computed, ref } from 'vue'
import type { AttachmentItem } from '../types/generated/types.gen'
import { useSpeech } from '../composables/useSpeech'
import { CHAT_MARKDOWN_OPTIONS, CHAT_MARKDOWN_PLUGINS } from '../utils/chatMarkdown'
import AttachmentThumb from './AttachmentThumb.vue'

const props = withDefaults(
  defineProps<{
    role: 'user' | 'assistant'
    content: string
    createdAt: string
    seq?: number | null
    turnId?: string | null
    showInspectTrace?: boolean
    attachments?: AttachmentItem[]
    loadAttachment?: (attachmentId: string) => Promise<Blob | null>
    canDeleteAttachment?: boolean
    deletingAttachmentIds?: string[]
    attachmentDeleteErrors?: Record<string, string>
  }>(),
  {
    seq: null,
    turnId: null,
    showInspectTrace: true,
    attachments: () => [],
    loadAttachment: undefined,
    canDeleteAttachment: false,
    deletingAttachmentIds: () => [],
    attachmentDeleteErrors: () => ({}),
  },
)

const emit = defineEmits<{
  inspectTrace: [turnId: string]
  openImage: [url: string, attachmentId: string]
  deleteAttachment: [attachmentId: string]
}>()

const visibleAttachmentDeleteError = computed(() => {
  for (const att of props.attachments) {
    const err = props.attachmentDeleteErrors[att.attachment_id]
    if (err) {
      return err
    }
  }
  return null
})

const actionsRevealed = ref(false)

const {
  supported: speechSupported,
  speaking: speechSpeaking,
  activeKey: speechActiveKey,
  preference: speechPreference,
  speak: speakMessage,
  stop: stopSpeech,
} = useSpeech()

const speechKey = computed(() => `bubble:${props.turnId ?? ''}:${props.content}`)

const authorLabel = computed(() => (props.role === 'user' ? 'You' : 'Purrcy'))

const canInspectTrace = computed(
  () => props.role === 'assistant' && Boolean(props.turnId) && props.showInspectTrace,
)

const canSpeak = computed(
  () => props.role === 'assistant'
    && speechSupported.value
    && speechPreference.value.enabled
    && Boolean(props.content.trim()),
)

const isSpeakingThisMessage = computed(
  () => speechSpeaking.value && speechActiveKey.value === speechKey.value,
)

const showBubbleActions = computed(() => canInspectTrace.value || canSpeak.value)

const formattedTime = computed(() => {
  const date = new Date(props.createdAt)
  if (Number.isNaN(date.getTime())) {
    return ''
  }
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
})

function handleBubbleClick(): void {
  if (!showBubbleActions.value) {
    return
  }
  actionsRevealed.value = !actionsRevealed.value
}

function handleInspectTrace(): void {
  if (!props.turnId) {
    return
  }
  actionsRevealed.value = false
  emit('inspectTrace', props.turnId)
}

function handleToggleSpeech(): void {
  if (!canSpeak.value) {
    return
  }
  if (isSpeakingThisMessage.value) {
    stopSpeech()
    return
  }
  speakMessage(props.content, speechKey.value)
}
</script>

<template>
  <article
    class="group flex w-full"
    :class="role === 'user' ? 'justify-end' : 'justify-start'"
    :data-role="role"
    :data-seq="seq ?? undefined"
  >
    <div
      class="flex max-w-[86%] flex-col sm:max-w-[75%]"
      :class="role === 'user' ? 'items-end' : 'items-start'"
    >
      <div
        data-testid="timeline-bubble-card"
        class="w-full rounded-2xl px-4 py-3 text-sm leading-relaxed shadow-xs"
        :class="
          role === 'user'
            ? 'bg-primary text-inverted'
            : 'border border-default bg-default text-highlighted'
        "
        @click="handleBubbleClick"
      >
        <header class="mb-1.5 flex items-center justify-between gap-3 text-[11px]">
          <span
            class="font-semibold tracking-wide"
            :class="role === 'user' ? 'opacity-90' : 'text-primary'"
          >
            {{ authorLabel }}
          </span>
          <time
            v-if="formattedTime"
            :datetime="createdAt"
            :class="role === 'user' ? 'opacity-75' : 'text-muted'"
          >
            {{ formattedTime }}
          </time>
        </header>

        <div
          v-if="attachments.length && loadAttachment"
          data-testid="bubble-attachments"
          class="flex flex-wrap gap-2"
          :class="{ 'mb-2': Boolean(content) || Boolean(visibleAttachmentDeleteError) }"
        >
          <template
            v-for="att in attachments"
            :key="att.attachment_id"
          >
            <AttachmentThumb
              v-if="(att.kind ?? 'image') === 'image'"
              :load="() => loadAttachment!(att.attachment_id)"
              :width="att.width ?? 160"
              :height="att.height ?? 120"
              :alt="att.filename || 'Attached image'"
              :deletable="canDeleteAttachment"
              :deleting="deletingAttachmentIds.includes(att.attachment_id)"
              @open="(url) => emit('openImage', url, att.attachment_id)"
              @delete="emit('deleteAttachment', att.attachment_id)"
            />
            <AttachmentFileCard
              v-else
              :filename="att.filename || 'attachment'"
              :mime-type="att.mime_type"
              :byte-size="att.byte_size"
              :load="() => loadAttachment!(att.attachment_id)"
              :deletable="canDeleteAttachment"
              :deleting="deletingAttachmentIds.includes(att.attachment_id)"
              :tone="role"
              @delete="emit('deleteAttachment', att.attachment_id)"
            />
          </template>
        </div>
        <p
          v-if="visibleAttachmentDeleteError"
          role="alert"
          data-testid="attachment-delete-error"
          class="mb-1.5 text-xs"
          :class="role === 'user' ? 'opacity-90' : 'text-error'"
        >
          {{ visibleAttachmentDeleteError }}
        </p>
        <Markdown
          v-if="role === 'assistant' && content"
          :value="content"
          :options="CHAT_MARKDOWN_OPTIONS"
          :plugins="CHAT_MARKDOWN_PLUGINS"
          class="break-words *:first:mt-0 *:last:mb-0"
          data-role="assistant"
        />
        <p
          v-else-if="content"
          class="whitespace-pre-wrap break-words"
          data-role="user"
        >
          {{ content }}
        </p>
        <p
          v-else-if="!attachments.length"
          data-testid="attachment-removed-placeholder"
          class="text-xs italic"
          :class="role === 'user' ? 'opacity-75' : 'text-muted'"
        >
          Attachment removed
        </p>
      </div>

      <div
        v-if="showBubbleActions"
        class="mt-1 flex items-center gap-1 px-1"
      >
        <button
          v-if="canInspectTrace"
          type="button"
          data-testid="inspect-trace-btn"
          class="rounded-md px-1.5 py-0.5 text-[11px] font-medium text-muted transition-opacity hover:text-primary focus:text-primary focus:outline-none"
          :class="
            actionsRevealed
              ? 'opacity-100 pointer-events-auto'
              : 'opacity-0 pointer-events-none group-hover:opacity-100 group-hover:pointer-events-auto group-focus-within:opacity-100 group-focus-within:pointer-events-auto'
          "
          @click.stop="handleInspectTrace"
        >
          Inspect trace
        </button>
        <button
          v-if="canSpeak"
          type="button"
          data-testid="speak-reply-btn"
          :aria-label="isSpeakingThisMessage ? 'Stop speaking this reply' : 'Speak this reply'"
          :aria-pressed="isSpeakingThisMessage"
          :title="isSpeakingThisMessage ? 'Stop speaking' : 'Speak reply'"
          class="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-medium text-muted transition-opacity hover:text-primary focus:text-primary focus:outline-none"
          :class="
            actionsRevealed
              ? 'opacity-100 pointer-events-auto'
              : 'opacity-0 pointer-events-none group-hover:opacity-100 group-hover:pointer-events-auto group-focus-within:opacity-100 group-focus-within:pointer-events-auto'
          "
          @click.stop="handleToggleSpeech"
        >
          <UIcon
            :name="isSpeakingThisMessage ? 'i-lucide-square' : 'i-lucide-volume-2'"
            class="size-3"
            aria-hidden="true"
          />
          {{ isSpeakingThisMessage ? 'Stop' : 'Speak' }}
        </button>
      </div>
    </div>
  </article>
</template>
