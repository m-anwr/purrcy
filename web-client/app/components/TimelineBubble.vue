<script setup lang="ts">
import { computed, ref } from 'vue'
import type {
  AttachmentItem,
  MiniAppCardItem,
  ReminderCardItem,
} from '../types/generated/types.gen'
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
    reminderCards?: ReminderCardItem[]
    miniAppCards?: MiniAppCardItem[]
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
    reminderCards: () => [],
    miniAppCards: () => [],
  },
)

const emit = defineEmits<{
  inspectTrace: [turnId: string]
  openImage: [url: string, attachmentId: string]
  deleteAttachment: [attachmentId: string]
  acceptReminderOffer: [card: ReminderCardItem]
  undoReminder: [reminderId: string]
  editReminder: [reminderId: string]
  openMiniApp: [appId: string]
}>()

const offerCardStates = ref<Record<number, 'accepted' | 'dismissed'>>({})

function formatReminderCardTime(iso: string | null | undefined): string {
  if (!iso) return 'Undated'
  const dt = new Date(iso)
  if (Number.isNaN(dt.getTime())) return iso
  return dt.toLocaleString([], {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function acceptOffer(idx: number, card: ReminderCardItem): void {
  offerCardStates.value = { ...offerCardStates.value, [idx]: 'accepted' }
  emit('acceptReminderOffer', card)
}

function dismissOffer(idx: number): void {
  offerCardStates.value = { ...offerCardStates.value, [idx]: 'dismissed' }
}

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

        <!-- Compact inline Reminder confirmation & proactive offer cards -->
        <div
          v-if="reminderCards.length > 0"
          data-testid="timeline-reminder-cards"
          class="mt-2.5 flex flex-col gap-2"
          @click.stop
        >
          <template
            v-for="(card, idx) in reminderCards"
            :key="`${card.kind}-${card.reminder_id ?? idx}-${card.title}`"
          >
            <div
              v-if="!(card.kind === 'offer' && offerCardStates[idx] === 'dismissed')"
              :data-testid="card.kind === 'offer' ? 'reminder-offer-card' : 'reminder-confirmation-card'"
              class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-default bg-elevated/60 px-3 py-2 text-xs"
            >
              <div class="flex min-w-0 items-center gap-2">
                <UIcon
                  :name="card.kind === 'offer' ? 'i-lucide-bell-plus' : 'i-lucide-bell-check'"
                  class="size-4 shrink-0 text-primary"
                />
                <div class="min-w-0">
                  <p class="truncate font-semibold text-highlighted">
                    {{ card.title }}
                  </p>
                  <p class="truncate text-[11px] text-muted">
                    {{ formatReminderCardTime(card.remind_at) }}
                    <span v-if="card.recurrence"> · Repeats {{ card.recurrence }}</span>
                  </p>
                </div>
              </div>

              <div class="flex shrink-0 items-center gap-1.5">
                <template v-if="card.kind === 'offer'">
                  <span
                    v-if="offerCardStates[idx] === 'accepted'"
                    data-testid="reminder-offer-added"
                    class="font-medium text-success"
                  >
                    Added
                  </span>
                  <template v-else>
                    <UButton
                      size="xs"
                      color="primary"
                      variant="soft"
                      data-testid="reminder-offer-add"
                      @click="acceptOffer(idx, card)"
                    >
                      Add
                    </UButton>
                    <UButton
                      size="xs"
                      color="neutral"
                      variant="ghost"
                      data-testid="reminder-offer-dismiss"
                      @click="dismissOffer(idx)"
                    >
                      Dismiss
                    </UButton>
                  </template>
                </template>
                <template v-else>
                  <UButton
                    v-if="card.reminder_id && card.action === 'created'"
                    size="xs"
                    color="neutral"
                    variant="ghost"
                    data-testid="reminder-confirm-undo"
                    @click="emit('undoReminder', card.reminder_id)"
                  >
                    Undo
                  </UButton>
                  <UButton
                    v-if="card.reminder_id && card.action !== 'deleted'"
                    size="xs"
                    color="neutral"
                    variant="soft"
                    data-testid="reminder-confirm-edit"
                    @click="emit('editReminder', card.reminder_id)"
                  >
                    Edit
                  </UButton>
                </template>
              </div>
            </div>
          </template>
        </div>

        <!-- Compact inline Mini-App cards -->
        <div
          v-if="miniAppCards.length > 0"
          data-testid="timeline-mini-app-cards"
          class="mt-2.5 flex flex-col gap-2"
          @click.stop
        >
          <div
            v-for="card in miniAppCards"
            :key="`${card.app_id}-${card.version}-${card.action}`"
            data-testid="mini-app-timeline-card"
            class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-primary/30 bg-primary/5 px-3 py-2 text-xs"
          >
            <div class="flex min-w-0 items-center gap-2">
              <UIcon
                name="i-lucide-layout-grid"
                class="size-4 shrink-0 text-primary"
              />
              <div class="min-w-0">
                <p class="truncate font-semibold text-highlighted">
                  {{ card.title }}
                </p>
                <p class="truncate text-[11px] text-muted">
                  {{
                    card.action === 'state_updated'
                      ? 'State updated'
                      : card.action === 'updated'
                        ? `Updated · v${card.version}`
                        : 'Interactive Mini-App'
                  }}
                </p>
              </div>
            </div>
            <UButton
              size="xs"
              color="primary"
              variant="soft"
              data-testid="mini-app-card-open"
              @click="emit('openMiniApp', card.app_id)"
            >
              Open
            </UButton>
          </div>
        </div>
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
