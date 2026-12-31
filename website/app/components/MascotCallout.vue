<script setup lang="ts">
const props = withDefaults(
  defineProps<{
    state?:
      | 'greeting'
      | 'greeting-happy'
      | 'greeting-sparkle'
      | 'thinking'
      | 'thinking-curious'
      | 'thinking-reading'
      | 'executing'
      | 'executing-notes'
      | 'alert'
      | 'alert-bell'
      | 'completed'
      | 'completed-cheer'
      | 'dozing'
      | 'embarrassed'
    title?: string
    tone?: 'primary' | 'warning' | 'neutral'
  }>(),
  {
    state: 'greeting-happy',
    title: '',
    tone: 'primary',
  },
)

const toneClasses = computed(() => {
  switch (props.tone) {
    case 'warning':
      return 'border-amber-500/35 bg-amber-500/8 dark:bg-amber-400/8'
    case 'neutral':
      return 'border-default bg-elevated/60'
    default:
      return 'border-emerald-500/30 bg-emerald-500/8 dark:bg-emerald-400/8'
  }
})
</script>

<template>
  <div
    class="not-prose my-6 flex flex-col sm:flex-row items-start gap-4 rounded-2xl border p-4 sm:p-5"
    :class="toneClasses"
  >
    <img
      :src="`/mascot/${state}.webp`"
      :alt="`Purrcy mascot (${state})`"
      width="64"
      height="64"
      class="size-16 shrink-0 rounded-xl bg-default/80 p-1 ring-1 ring-default/70 object-contain"
    >
    <div class="min-w-0 flex-1 space-y-1.5 text-sm leading-relaxed text-toned">
      <p v-if="title" class="font-semibold text-highlighted text-base">
        {{ title }}
      </p>
      <div class="[&>p]:m-0 [&>p+p]:mt-2 [&_code]:rounded [&_code]:bg-elevated [&_code]:px-1.5 [&_code]:py-0.5 [&_code]:text-xs">
        <slot />
      </div>
    </div>
  </div>
</template>
