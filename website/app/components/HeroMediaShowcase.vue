<script setup lang="ts">
const activeSlide = ref<'loop' | 'companion' | 'settings' | 'android'>('loop')

/*
 * HERO-MEDIA-SLOT: Replace mascot fallback visuals below with recorded media once committed:
 *   1. website/public/media/hero-loop.gif (20-30s silent loop: Companion Mode -> Mascot State -> Approval Gate -> Mini-App)
 *   2. website/public/media/companion-chat-modes.png (Desktop Companion Mode & Chat Mode)
 *   3. website/public/media/settings-drawer.png (Settings Drawer: BYOK providers & Autonomy Level)
 *   4. website/public/media/android-floating-bubble.png (Android Paired Device Floating Bubble preview)
 */
const slides = [
  {
    id: 'loop' as const,
    label: '20–30s Hero Loop',
    badge: 'Companion Mode · Approval Gate · Mini-App',
    mediaSlotPath: 'website/public/media/hero-loop.gif',
    mascot: '/mascot/executing.webp',
    mascotAlt: 'Purrcy typing on a laptop during an active Turn',
    caption:
      'Watch Purrcy transition through live Mascot States on the Floating Status Stage, pause at an Approval Gate before running a local command, and build an interactive Mini-App on the Timeline.',
    highlights: [
      'Live Mascot State transitions (Thinking → Executing → Alert → Completed)',
      'Explicit Approval Gate confirmation before side effects',
      'Interactive sandboxed Mini-App synced across Paired Devices',
    ],
  },
  {
    id: 'companion' as const,
    label: 'Companion & Chat Modes',
    badge: 'Desktop & Mobile Web/PWA',
    mediaSlotPath: 'website/public/media/companion-chat-modes.png',
    mascot: '/mascot/greeting-happy.webp',
    mascotAlt: 'Purrcy smiling in Companion Mode',
    caption:
      'Switch seamlessly between Companion Mode (mascot, Response Box, Reading Sheet, and Petting) and full-screen Chat Mode on a single continuous Timeline.',
    highlights: [
      'Single continuous Timeline across all Paired Devices',
      'Companion Mode with concise Captions and expandable Reading Sheet',
      'Full-screen Chat Mode with Floating Status Stage above the composer',
    ],
  },
  {
    id: 'settings' as const,
    label: 'Settings Drawer',
    badge: 'Host Settings & Device Settings',
    mediaSlotPath: 'website/public/media/settings-drawer.png',
    mascot: '/mascot/thinking-reading.webp',
    mascotAlt: 'Purrcy inspecting Settings Drawer configuration',
    caption:
      'Configure model providers, Autonomy Level (Careful, Balanced, Auto), Standing Approvals, Memory Entries, Extensions, and Paired Devices without leaving the Timeline.',
    highlights: [
      'Bring your own keys (300+ catalog providers & gateways, custom endpoints) or local Ollama / LM Studio',
      'Inspect and revoke Paired Devices or Standing Approvals in one click',
      'Device Settings stay local while Host Settings sync everywhere',
    ],
  },
  {
    id: 'android' as const,
    label: 'Android Floating Bubble',
    badge: 'Android Paired Device Preview',
    mediaSlotPath: 'website/public/media/android-floating-bubble.png',
    mascot: '/mascot/alert-bell.webp',
    mascotAlt: 'Purrcy ringing a bell for an Alarm Reminder or Notification',
    caption:
      'Reach Purrcy over any app with the opt-in Floating Bubble, receive Alarm Reminders, and opt into Device Tools, Captured Notifications, and Saved Places Context Signals.',
    highlights: [
      'Opt-in system-wide Floating Bubble over any Android app',
      'Alarm Reminders that ring until you check in',
      'Every sensitive permission is opt-in and runs behind Approval Gates',
    ],
  },
]

const current = computed(() => slides.find((s) => s.id === activeSlide.value) ?? slides[0]!)
</script>

<template>
  <div class="space-y-6">
    <div class="flex flex-wrap items-center justify-center gap-2">
      <UButton
        v-for="slide in slides"
        :key="slide.id"
        size="sm"
        :color="activeSlide === slide.id ? 'primary' : 'neutral'"
        :variant="activeSlide === slide.id ? 'solid' : 'soft'"
        @click="activeSlide = slide.id"
      >
        {{ slide.label }}
      </UButton>
    </div>

    <div
      class="rounded-3xl border border-default bg-default/90 shadow-lg overflow-hidden"
    >
      <div class="flex items-center justify-between border-b border-default/70 px-5 py-3 bg-elevated/50">
        <div class="flex items-center gap-2">
          <span class="size-2.5 rounded-full bg-rose-400/80" />
          <span class="size-2.5 rounded-full bg-amber-400/80" />
          <span class="size-2.5 rounded-full bg-emerald-400/80" />
          <span class="ml-2 text-xs font-mono text-muted">https://app.purrcy.ai</span>
        </div>
        <UBadge color="primary" variant="subtle" size="sm">
          {{ current.badge }}
        </UBadge>
      </div>

      <div class="grid gap-8 p-6 sm:p-10 md:grid-cols-12 items-center">
        <!-- HERO-MEDIA-SLOT: Swap mascot fallback for current.mediaSlotPath once recorded media is committed -->
        <div
          :data-media-slot="current.mediaSlotPath"
          class="md:col-span-5 flex flex-col items-center justify-center rounded-2xl bg-elevated/60 border border-default/70 p-6 text-center space-y-4"
        >
          <img
            :src="current.mascot"
            :alt="current.mascotAlt"
            width="160"
            height="160"
            class="size-36 sm:size-40 object-contain purrcy-mascot-float"
          >
          <div class="inline-flex items-center gap-2 rounded-full bg-default px-3 py-1 text-xs font-medium text-toned ring-1 ring-default">
            <span class="size-2 rounded-full bg-emerald-500" />
            <span>Host Node connected · Local-first</span>
          </div>
        </div>

        <div class="md:col-span-7 space-y-5">
          <div class="space-y-2">
            <h3 class="text-xl sm:text-2xl font-bold text-highlighted tracking-tight">
              {{ current.label }}
            </h3>
            <p class="text-muted leading-relaxed">
              {{ current.caption }}
            </p>
          </div>

          <ul class="space-y-2.5">
            <li
              v-for="point in current.highlights"
              :key="point"
              class="flex items-start gap-2.5 text-sm text-toned"
            >
              <UIcon name="i-lucide-check-circle-2" class="size-4.5 text-primary shrink-0 mt-0.5" />
              <span>{{ point }}</span>
            </li>
          </ul>
        </div>
      </div>
    </div>
  </div>
</template>
