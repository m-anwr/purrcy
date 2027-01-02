<script setup lang="ts">
useSeoMeta({
  title: 'A proactive, private AI companion',
  titleTemplate: 'Purrcy — %s',
  description:
    'Purrcy is a proactive, private AI companion running continuously on your own Host Node (Linux, Apple Silicon macOS, or Windows via WSL2) and pairing with your browser and phone. Bring your own models: Anthropic, OpenAI, Google Gemini, OpenRouter, or local Ollama.',
})

const mascotStates = [
  {
    id: 'greeting-sparkle',
    label: 'Greeting',
    line: 'Ready on your Host Node — private, fast, and paired in under 5 minutes.',
  },
  {
    id: 'thinking',
    label: 'Thinking',
    line: 'Recalling Memory Entries and planning the next Turn on your Timeline.',
  },
  {
    id: 'executing',
    label: 'Executing',
    line: 'Running local Tool Runs, Background Tasks, or building an interactive Mini-App.',
  },
  {
    id: 'alert',
    label: 'Alert',
    line: 'Paused at an Approval Gate so you stay in control before any side effect runs.',
  },
  {
    id: 'completed-cheer',
    label: 'Completed',
    line: 'Done! Results synced across every Paired Device with a full Turn Trace.',
  },
]

const selectedState = ref(mascotStates[0]!)

const providers = [
  {
    name: 'Anthropic',
    detail: 'Claude models with prompt caching and strong tool use',
    icon: 'i-lucide-sparkles',
  },
  {
    name: 'OpenAI',
    detail: 'GPT & reasoning models with vision and structured outputs',
    icon: 'i-lucide-cpu',
  },
  {
    name: 'Google Gemini',
    detail: 'Fast multimodal models with generous context windows',
    icon: 'i-lucide-orbit',
  },
  {
    name: 'OpenRouter',
    detail: 'Switch between dozens of frontier and open-weight models',
    icon: 'i-lucide-git-branch',
  },
  {
    name: 'Local Ollama',
    detail: 'Run completely offline on your own local GPU or CPU',
    icon: 'i-lucide-shield-check',
  },
]

const differentiators = [
  {
    title: 'Proactive without being noisy',
    icon: 'i-lucide-bell-ring',
    description:
      'Set first-class Reminders, persistent Alarm Reminders, and unattended Routines triggered by schedules, Captured Notifications, Context Signals, or watched folders — silent unless there is something worth reporting.',
  },
  {
    title: 'Private by architecture',
    icon: 'i-lucide-lock',
    description:
      'Your Host Node owns your Timeline, Memory Entries, Rolling Summary, and local Tool Runs. No Purrcy cloud stores your chats, files, or API keys.',
  },
  {
    title: 'Safety with real boundaries',
    icon: 'i-lucide-shield-alert',
    description:
      'Choose your Autonomy Level (Careful, Balanced, or Auto) with an Approval Gate hard floor, Standing Approvals, Turn Grants, and a Quarantined Reader isolating Untrusted External Content.',
  },
  {
    title: 'Companion Mode + Chat Mode',
    icon: 'i-lucide-heart-handshake',
    description:
      'Live Mascot States keep you oriented in Companion Mode (with Captions, Reading Sheet, and Petting) or full-screen Chat Mode with the Floating Status Stage.',
  },
  {
    title: 'Interactive Mini-Apps & Extensions',
    icon: 'i-lucide-blocks',
    description:
      'Ask Purrcy to build self-contained Mini-Apps synced across Paired Devices, or extend its reach with reusable Skills and local or remote MCP Servers.',
  },
  {
    title: 'Real workstation & phone reach',
    icon: 'i-lucide-smartphone',
    description:
      'Run local shell commands, browse with an isolated Browser Profile and Browser Handoff, and pair the opt-in Android Paired Device for Device Tools, Saved Places, and the Floating Bubble.',
  },
]

const quickSteps = [
  {
    step: '1',
    title: 'Install Purrcy',
    command: 'uv tool install purrcy',
  },
  {
    step: '2',
    title: 'Start the Host Node',
    command: 'purrcy service install',
  },
  {
    step: '3',
    title: 'Pair with app.purrcy.ai',
    command: 'purrcy pair',
  },
  {
    step: '4',
    title: 'Connect a model & say hi',
    command: 'Add an API key or Ollama URL in Settings Drawer',
  },
]
</script>

<template>
  <div>
    <!-- Hero -->
    <section class="purrcy-hero-glow border-b border-default/70">
      <UContainer class="py-16 sm:py-24">
        <div class="grid gap-12 lg:grid-cols-12 items-center">
          <div class="lg:col-span-7 space-y-6">
            <div class="inline-flex items-center gap-2 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-1 text-xs font-medium text-emerald-700 dark:text-emerald-300">
              <span class="size-2 rounded-full bg-emerald-500" />
              <span>Open Source (Apache-2.0) · Self-Hosted Host Node + Web/PWA + Android Preview</span>
            </div>

            <h1 id="hero" class="text-4xl sm:text-5xl lg:text-6xl font-bold tracking-tight text-highlighted leading-[1.08]">
              A proactive, private AI companion
            </h1>

            <p class="text-lg sm:text-xl text-muted leading-relaxed max-w-2xl">
              Purrcy runs continuously on your own <strong>Host Node</strong> (Linux, Apple Silicon
              macOS, or Windows via WSL2) and pairs with your browser and phone — keeping your
              <strong>Timeline</strong>, long-term <strong>Memory Entries</strong>,
              <strong>Reminders</strong>, <strong>Routines</strong>, and local tools under your
              roof.
            </p>

            <div class="flex flex-wrap items-center gap-3 pt-1">
              <UButton
                to="/docs/quick-start/host-node"
                color="primary"
                size="lg"
                icon="i-lucide-rocket"
              >
                Get Started
              </UButton>

              <UButton
                to="#see-purrcy-in-action"
                color="neutral"
                variant="outline"
                size="lg"
                icon="i-lucide-play-circle"
              >
                Watch 3-min Video
              </UButton>

              <UButton
                to="https://app.purrcy.ai"
                target="_blank"
                color="neutral"
                variant="ghost"
                size="lg"
                trailing-icon="i-lucide-arrow-up-right"
              >
                Open app.purrcy.ai
              </UButton>

              <UButton
                to="/docs"
                color="neutral"
                variant="ghost"
                size="lg"
                icon="i-lucide-book-open"
              >
                Read the Docs
              </UButton>
            </div>

            <p class="text-xs text-dimmed">
              Works on localhost in under 5 minutes with zero tunnel setup. Pair your phone over
              Tailscale Serve whenever you are ready.
            </p>
          </div>

          <div class="lg:col-span-5">
            <div class="rounded-3xl border border-default bg-default/90 p-6 sm:p-8 shadow-lg space-y-5">
              <div class="flex flex-col items-center text-center space-y-4">
                <img
                  :src="`/mascot/${selectedState.id}.webp`"
                  :alt="`Purrcy mascot in ${selectedState.label} state`"
                  width="192"
                  height="192"
                  class="size-44 sm:size-48 object-contain purrcy-mascot-float"
                >

                <div class="space-y-1.5">
                  <UBadge color="primary" variant="subtle" size="sm">
                    Mascot State · {{ selectedState.label }}
                  </UBadge>
                  <p class="text-sm text-toned leading-relaxed min-h-[2.75rem]">
                    {{ selectedState.line }}
                  </p>
                </div>
              </div>

              <div class="flex flex-wrap justify-center gap-1.5 pt-2 border-t border-default/70">
                <UButton
                  v-for="state in mascotStates"
                  :key="state.id"
                  size="xs"
                  :color="selectedState.id === state.id ? 'primary' : 'neutral'"
                  :variant="selectedState.id === state.id ? 'soft' : 'ghost'"
                  @click="selectedState = state"
                >
                  {{ state.label }}
                </UButton>
              </div>
            </div>
          </div>
        </div>
      </UContainer>
    </section>

    <!-- Hero Media Showcase -->
    <section class="py-16 sm:py-20">
      <UContainer class="space-y-10">
        <div class="text-center max-w-2xl mx-auto space-y-3">
          <h2 id="see-purrcy-in-action" class="text-3xl sm:text-4xl font-bold tracking-tight text-highlighted">
            See Purrcy in action
          </h2>
          <p class="text-muted text-base sm:text-lg">
            Designed to feel like a calm, capable companion — never a cluttered dashboard.
          </p>
        </div>

        <div class="max-w-4xl mx-auto">
          <QuickStartVideo />
        </div>

        <HeroMediaShowcase />
      </UContainer>
    </section>

    <!-- Positive BYOK Positioning -->
    <section class="py-16 sm:py-20 border-y border-default/70 bg-elevated/35">
      <UContainer class="space-y-10">
        <div class="max-w-2xl space-y-3">
          <UBadge color="primary" variant="subtle">Bring Your Own Models</UBadge>
          <h2 id="bring-your-own-models" class="text-3xl sm:text-4xl font-bold tracking-tight text-highlighted">
            Use the models you love — cloud or completely local
          </h2>
          <p class="text-muted text-base sm:text-lg leading-relaxed">
            Purrcy connects directly from your <strong>Host Node</strong> to your chosen provider.
            Mix frontier models for deep reasoning with fast or local models for everyday
            <strong>Turns</strong>, <strong>Routines</strong>, and <strong>Memory Entries</strong>.
          </p>
        </div>

        <div class="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
          <UCard
            v-for="provider in providers"
            :key="provider.name"
            class="bg-default/90"
          >
            <div class="space-y-2.5">
              <div class="inline-flex items-center justify-center size-9 rounded-xl bg-emerald-500/12 text-primary">
                <UIcon :name="provider.icon" class="size-5" />
              </div>
              <h3 class="font-semibold text-highlighted">
                {{ provider.name }}
              </h3>
              <p class="text-sm text-muted leading-relaxed">
                {{ provider.detail }}
              </p>
            </div>
          </UCard>
        </div>
      </UContainer>
    </section>

    <!-- What makes Purrcy different -->
    <section class="py-16 sm:py-20">
      <UContainer class="space-y-10">
        <div class="max-w-2xl space-y-3">
          <UBadge color="warning" variant="subtle">Built for real daily use</UBadge>
          <h2 id="what-makes-purrcy-different" class="text-3xl sm:text-4xl font-bold tracking-tight text-highlighted">
            What makes Purrcy different
          </h2>
          <p class="text-muted text-base sm:text-lg leading-relaxed">
            Every concept in Purrcy is designed around long-lived continuity, transparent
            permissions, and genuine usefulness on your own workstation and phone.
          </p>
        </div>

        <div class="grid gap-5 md:grid-cols-2 lg:grid-cols-3">
          <UCard
            v-for="item in differentiators"
            :key="item.title"
            class="bg-default/90"
          >
            <div class="space-y-3">
              <div class="inline-flex items-center justify-center size-10 rounded-xl bg-emerald-500/12 text-primary">
                <UIcon :name="item.icon" class="size-5" />
              </div>
              <h3 class="text-lg font-semibold text-highlighted">
                {{ item.title }}
              </h3>
              <p class="text-sm text-muted leading-relaxed">
                {{ item.description }}
              </p>
            </div>
          </UCard>
        </div>
      </UContainer>
    </section>

    <!-- 4-step Quick Start CTA -->
    <section class="py-16 sm:py-20">
      <UContainer>
        <div class="rounded-3xl border border-emerald-500/25 bg-default/90 p-8 sm:p-12 shadow-sm">
          <div class="grid gap-10 lg:grid-cols-12 items-center">
            <div class="lg:col-span-5 space-y-4">
              <img
                src="/mascot/completed-cheer.webp"
                alt="Purrcy cheering"
                width="88"
                height="88"
                class="size-20 object-contain"
              >
              <h2 id="start-in-under-five-minutes" class="text-3xl font-bold tracking-tight text-highlighted">
                Running in under 5 minutes
              </h2>
              <p class="text-muted leading-relaxed">
                Start on Linux, Apple Silicon macOS, or Windows (WSL2) over localhost with zero
                tunnel configuration, then pair your phone over Tailscale Serve or try the Android
                <strong>Paired Device</strong> preview.
              </p>
              <div class="flex flex-wrap gap-3 pt-2">
                <UButton to="/docs/quick-start/host-node" color="primary" size="md" icon="i-lucide-terminal">
                  Host Node Quick Start
                </UButton>
                <UButton
                  to="https://youtu.be/ghNirvE0A70"
                  target="_blank"
                  color="neutral"
                  variant="outline"
                  size="md"
                  icon="i-lucide-play-circle"
                >
                  Watch 3-min video
                </UButton>
                <UButton
                  to="/docs/quick-start/android"
                  color="neutral"
                  variant="ghost"
                  size="md"
                  icon="i-lucide-smartphone"
                >
                  Android Preview
                </UButton>
              </div>
            </div>

            <div class="lg:col-span-7 space-y-3">
              <div
                v-for="item in quickSteps"
                :key="item.step"
                class="flex items-start gap-4 rounded-2xl border border-default/80 bg-elevated/50 p-4"
              >
                <span class="inline-flex size-7 shrink-0 items-center justify-center rounded-full bg-primary text-inverted text-xs font-bold">
                  {{ item.step }}
                </span>
                <div class="min-w-0 flex-1 space-y-1">
                  <p class="text-sm font-semibold text-highlighted">
                    {{ item.title }}
                  </p>
                  <code class="block text-xs sm:text-sm font-mono text-primary break-all">
                    {{ item.command }}
                  </code>
                </div>
              </div>
            </div>
          </div>
        </div>
      </UContainer>
    </section>
  </div>
</template>
