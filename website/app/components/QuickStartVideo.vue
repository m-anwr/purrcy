<script setup lang="ts">
const props = withDefaults(
  defineProps<{
    videoId?: string
    title?: string
    subtitle?: string
  }>(),
  {
    videoId: 'ghNirvE0A70',
    title: 'Purrcy in 3 minutes — Quick Start walkthrough',
    subtitle: 'Watch the full setup from installing the Host Node to pairing your browser and chatting on the Timeline.',
  },
)

const isPlaying = ref(false)

const watchUrl = computed(() => `https://youtu.be/${props.videoId}`)
const embedUrl = computed(
  () => `https://www.youtube-nocookie.com/embed/${props.videoId}?autoplay=1&rel=0`,
)
</script>

<template>
  <figure class="not-prose my-6 space-y-2.5">
    <div
      class="relative aspect-video w-full overflow-hidden rounded-2xl border border-default bg-stone-950 shadow-lg"
    >
      <iframe
        v-if="isPlaying"
        :src="embedUrl"
        :title="title"
        class="size-full border-0"
        allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share"
        allowfullscreen
        referrerpolicy="strict-origin-when-cross-origin"
      />

      <button
        v-else
        type="button"
        :aria-label="`Play video: ${title}`"
        class="group relative flex size-full cursor-pointer flex-col items-center justify-center gap-4 overflow-hidden bg-gradient-to-br from-stone-900 via-stone-950 to-emerald-950/90 p-6 text-center text-stone-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-inset"
        @click="isPlaying = true"
      >
        <div
          aria-hidden="true"
          class="pointer-events-none absolute inset-0 bg-[radial-gradient(500px_240px_at_50%_40%,rgba(16,185,129,0.2),transparent_70%)]"
        />

        <img
          src="/mascot/greeting-sparkle.webp"
          alt=""
          aria-hidden="true"
          width="96"
          height="96"
          class="relative size-18 sm:size-24 object-contain drop-shadow-lg transition-transform duration-200 group-hover:scale-105"
        >

        <div class="relative flex flex-col items-center gap-2 max-w-lg">
          <span
            class="inline-flex items-center gap-1.5 rounded-full border border-emerald-400/35 bg-emerald-500/15 px-3 py-0.5 text-xs font-medium text-emerald-200"
          >
            <UIcon name="i-lucide-clock" class="size-3.5" />
            <span>3-minute Quick Start</span>
          </span>

          <span class="text-base sm:text-xl font-semibold tracking-tight text-white">
            {{ title }}
          </span>

          <span class="hidden sm:block text-xs sm:text-sm text-stone-300 leading-relaxed">
            {{ subtitle }}
          </span>
        </div>

        <span
          class="relative inline-flex items-center gap-2 rounded-full bg-emerald-500 px-5 py-2.5 text-sm font-semibold text-stone-950 shadow-md transition-all duration-200 group-hover:bg-emerald-400 group-hover:scale-105"
        >
          <UIcon name="i-lucide-play" class="size-4 fill-current" />
          <span>Play video</span>
        </span>
      </button>
    </div>

    <figcaption class="flex flex-wrap items-center justify-between gap-2 px-1 text-xs text-muted">
      <span>Privacy-first embed: loads YouTube (<code>youtube-nocookie.com</code>) only when you press play.</span>
      <a
        :href="watchUrl"
        target="_blank"
        rel="noopener noreferrer"
        class="inline-flex items-center gap-1 font-medium text-primary hover:underline"
      >
        <span>Watch on YouTube</span>
        <UIcon name="i-lucide-external-link" class="size-3.5" />
      </a>
    </figcaption>
  </figure>
</template>
