<script setup lang="ts">
interface MascotStateItem {
  name: string
  asset: string
  summary: string
}

const states: MascotStateItem[] = [
  {
    name: 'Greeting',
    asset: 'greeting-happy',
    summary: 'Ready and attentive on the Timeline when you open a Paired Device or start chatting.',
  },
  {
    name: 'Thinking',
    asset: 'thinking',
    summary: 'Reasoning through your prompt, recalling context, or planning the next step.',
  },
  {
    name: 'Executing',
    asset: 'executing',
    summary: 'Actively running a local or web action on your Host Node during a Turn.',
  },
  {
    name: 'Alert',
    asset: 'alert',
    summary: 'Paused and waiting for your explicit confirmation before proceeding.',
  },
  {
    name: 'Completed',
    asset: 'completed-cheer',
    summary: 'Finished the Turn cleanly and delivered the final reply to the Timeline.',
  },
  {
    name: 'Dozing',
    asset: 'dozing',
    summary: 'Idle and resting quietly between Turns while your Host Node stays online.',
  },
  {
    name: 'Embarrassed',
    asset: 'embarrassed',
    summary: 'Hit an error, model fallback, or hiccup and wants you to know what went wrong.',
  },
]
</script>

<template>
  <div class="not-prose my-6 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3.5">
    <div
      v-for="item in states"
      :key="item.name"
      class="flex items-start gap-3.5 rounded-2xl border border-default/80 bg-elevated/45 p-3.5"
    >
      <img
        :src="`/mascot/${item.asset}.webp`"
        :alt="`Purrcy mascot in the ${item.name} state`"
        width="56"
        height="56"
        loading="lazy"
        class="size-14 shrink-0 rounded-xl bg-default/90 p-1 ring-1 ring-default/70 object-contain"
      >
      <div class="min-w-0">
        <p class="text-sm font-semibold text-highlighted">
          {{ item.name }}
        </p>
        <p class="mt-0.5 text-xs leading-relaxed text-toned">
          {{ item.summary }}
        </p>
      </div>
    </div>
  </div>
</template>
