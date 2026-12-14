<script setup lang="ts">
import { computed, ref } from 'vue'
import { renderSafeMarkdown } from '../utils/markdown'

const props = defineProps<{
  role: 'user' | 'assistant'
  content: string
  createdAt: string
  turnId?: string | null
}>()

const emit = defineEmits<{
  inspectTrace: [turnId: string]
}>()

const actionsRevealed = ref(false)

const authorLabel = computed(() => (props.role === 'user' ? 'You' : 'Purrcy'))

const canInspectTrace = computed(() => props.role === 'assistant' && Boolean(props.turnId))

const renderedHtml = computed(() => renderSafeMarkdown(props.content))

const formattedTime = computed(() => {
  const date = new Date(props.createdAt)
  if (Number.isNaN(date.getTime())) {
    return ''
  }
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
})

function handleBubbleClick(): void {
  if (!canInspectTrace.value) {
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
</script>

<template>
  <article
    class="group flex w-full"
    :class="role === 'user' ? 'justify-end' : 'justify-start'"
    :data-role="role"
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
            ? 'bg-emerald-600 text-white'
            : 'border border-slate-800 bg-slate-900/90 text-slate-100'
        "
        @click="handleBubbleClick"
      >
        <header class="mb-1.5 flex items-center justify-between gap-3 text-[11px]">
          <span
            class="font-semibold tracking-wide"
            :class="role === 'user' ? 'text-emerald-100' : 'text-emerald-400'"
          >
            {{ authorLabel }}
          </span>
          <time
            v-if="formattedTime"
            :datetime="createdAt"
            :class="role === 'user' ? 'text-emerald-100/80' : 'text-slate-400'"
          >
            {{ formattedTime }}
          </time>
        </header>

        <!-- eslint-disable vue/no-v-html -->
        <div
          class="purrcy-markdown break-words [&_code]:rounded [&_code]:bg-slate-950/60 [&_code]:px-1 [&_code]:py-0.5 [&_code]:font-mono [&_code]:text-xs"
          v-html="renderedHtml"
        />
        <!-- eslint-enable vue/no-v-html -->
      </div>

      <div
        v-if="canInspectTrace"
        class="mt-1 flex items-center px-1"
      >
        <button
          type="button"
          data-testid="inspect-trace-btn"
          class="rounded-md px-1.5 py-0.5 text-[11px] font-medium text-slate-400 transition-opacity hover:text-emerald-300 focus:text-emerald-300 focus:outline-none"
          :class="
            actionsRevealed
              ? 'opacity-100 pointer-events-auto'
              : 'opacity-0 pointer-events-none group-hover:opacity-100 group-hover:pointer-events-auto group-focus-within:opacity-100 group-focus-within:pointer-events-auto'
          "
          @click.stop="handleInspectTrace"
        >
          Inspect trace
        </button>
      </div>
    </div>
  </article>
</template>
