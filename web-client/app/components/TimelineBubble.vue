<script setup lang="ts">
import { computed } from 'vue'
import { renderSafeMarkdown } from '../utils/markdown'

const props = defineProps<{
  role: 'user' | 'assistant'
  content: string
  createdAt: string
  streaming?: boolean
}>()

const authorLabel = computed(() => (props.role === 'user' ? 'You' : 'Purrcy'))

const renderedHtml = computed(() => renderSafeMarkdown(props.content))

const formattedTime = computed(() => {
  const date = new Date(props.createdAt)
  if (Number.isNaN(date.getTime())) {
    return ''
  }
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
})
</script>

<template>
  <article
    class="flex w-full"
    :class="role === 'user' ? 'justify-end' : 'justify-start'"
    :data-role="role"
  >
    <div
      class="max-w-[86%] sm:max-w-[75%] rounded-2xl px-4 py-3 text-sm leading-relaxed shadow-xs"
      :class="
        role === 'user'
          ? 'bg-emerald-600 text-white'
          : 'border border-slate-800 bg-slate-900/90 text-slate-100'
      "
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
  </article>
</template>
