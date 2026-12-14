<script setup lang="ts">
import { computed } from 'vue'
import type { MascotState, PendingApprovalSnapshot } from '../types/generated/types.gen'
import type { StageLayout } from '../utils/stageLayout'
import ApprovalGateCard from './ApprovalGateCard.vue'

const props = withDefaults(
  defineProps<{
    layout: StageLayout
    visible: boolean
    mascotState: MascotState
    stageText: string
    spriteUrl: string
    activeTurnId: string | null
    elapsedLabel?: string
    retryAvailable?: boolean
    actionLabel?: string
    pendingApproval?: PendingApprovalSnapshot | null
  }>(),
  {
    elapsedLabel: '',
    retryAvailable: false,
    actionLabel: '',
    pendingApproval: null,
  },
)

const emit = defineEmits<{
  cancel: []
  retry: []
  action: []
  approve: [approvalId: string]
  reject: [approvalId: string]
}>()

const hasApproval = computed(() => Boolean(props.pendingApproval))

const isCompactCenter = computed(
  () =>
    props.layout === 'center'
    && (props.retryAvailable
      || Boolean(props.actionLabel)
      || hasApproval.value
      || props.mascotState === 'alert'),
)

const isAnimated = computed(
  () => props.mascotState === 'thinking' || props.mascotState === 'executing',
)

const accentClasses = computed(() => {
  switch (props.mascotState) {
    case 'alert':
      return 'border-amber-400/70 bg-amber-50/95 dark:border-amber-500/50 dark:bg-amber-950/40'
    case 'embarrassed':
      return 'border-rose-400/70 bg-rose-50/95 dark:border-rose-500/50 dark:bg-rose-950/40'
    case 'completed':
      return 'border-emerald-400/70 bg-emerald-50/95 dark:border-emerald-500/50 dark:bg-emerald-950/40'
    default:
      return 'border-slate-200 bg-white/95 dark:border-slate-700/80 dark:bg-slate-900/95'
  }
})
</script>

<template>
  <div
    class="pointer-events-none w-full"
    :class="layout === 'dock' ? 'pb-0' : 'pb-2'"
    style="
      padding-left: max(0.75rem, env(safe-area-inset-left));
      padding-right: max(0.75rem, env(safe-area-inset-right));
    "
  >
    <!-- Peeking Center Stage (default: centered peeking mascot on sm+, collapses to compact horizontal header on mobile) -->
    <div
      v-if="layout === 'center'"
      data-stage-layout="center"
      :data-stage-compact="isCompactCenter ? 'true' : 'false'"
      class="stage-transition pointer-events-auto mx-auto flex w-full flex-col items-center gap-1.5"
      :class="hasApproval ? 'max-w-lg' : 'max-w-md'"
      :hidden="!visible"
      role="status"
      aria-live="polite"
    >
      <template v-if="isCompactCenter">
        <!-- Desktop/tablet: signature centered peeking mascot resting cleanly above the card -->
        <div class="hidden h-[84px] w-[92px] items-end justify-center drop-shadow-md sm:flex">
          <img
            :src="spriteUrl"
            :alt="`Purrcy ${mascotState}`"
            width="92"
            height="92"
            class="h-[92px] w-[92px] object-contain"
          >
        </div>

        <div
          class="flex w-full flex-col gap-2.5 rounded-2xl border px-4 py-3 shadow-lg backdrop-blur-md"
          :class="accentClasses"
        >
          <!-- Mobile (< sm): compact horizontal header -->
          <div class="flex w-full items-center gap-3 sm:hidden">
            <div class="flex h-12 w-12 shrink-0 items-center justify-center">
              <img
                :src="spriteUrl"
                :alt="`Purrcy ${mascotState}`"
                width="48"
                height="48"
                class="h-12 w-12 object-contain"
              >
            </div>

            <div class="min-w-0 flex-1">
              <div class="flex flex-wrap items-center gap-1.5">
                <p class="m-0 text-xs font-semibold text-slate-900 dark:text-slate-100">
                  {{ stageText }}
                </p>
                <span
                  v-if="pendingApproval?.tool_name"
                  class="rounded bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-amber-800 ring-1 ring-amber-500/40 dark:bg-amber-500/20 dark:text-amber-200 dark:ring-amber-400/40"
                >
                  {{ pendingApproval.tool_name }}
                </span>
                <span
                  v-if="activeTurnId && elapsedLabel"
                  class="ml-auto shrink-0 font-mono text-[11px] text-amber-700/80 dark:text-amber-200/80"
                >
                  {{ elapsedLabel }}
                </span>
              </div>
              <p
                v-if="pendingApproval"
                class="m-0 mt-0.5 truncate text-xs text-amber-800/90 dark:text-amber-100/90"
              >
                {{ pendingApproval.action_summary }}
              </p>
            </div>

            <button
              v-if="!hasApproval && retryAvailable"
              type="button"
              class="shrink-0 rounded-lg bg-rose-500/15 px-3 py-1.5 text-xs font-semibold text-rose-700 ring-1 ring-rose-500/40 hover:bg-rose-500/25 dark:bg-rose-500/20 dark:text-rose-100 dark:ring-rose-400/40 dark:hover:bg-rose-500/30"
              @click="emit('retry')"
            >
              Retry
            </button>
            <button
              v-else-if="!hasApproval && actionLabel"
              type="button"
              class="shrink-0 rounded-lg bg-amber-500/15 px-3 py-1.5 text-xs font-semibold text-amber-800 ring-1 ring-amber-500/50 hover:bg-amber-500/25 dark:bg-amber-500/20 dark:text-amber-100 dark:ring-amber-400/50 dark:hover:bg-amber-500/30"
              @click="emit('action')"
            >
              {{ actionLabel }}
            </button>
          </div>

          <!-- Desktop/tablet (sm+): centered stage header -->
          <div class="hidden w-full flex-col items-center text-center sm:flex">
            <div class="flex flex-wrap items-center justify-center gap-2">
              <span
                class="h-2 w-2 shrink-0 rounded-full"
                :class="{
                  'bg-amber-500 dark:bg-amber-400': mascotState === 'alert',
                  'bg-rose-500 dark:bg-rose-400': mascotState === 'embarrassed',
                  'bg-emerald-500 dark:bg-emerald-400': mascotState !== 'alert' && mascotState !== 'embarrassed',
                }"
              />
              <p class="m-0 text-sm font-semibold text-slate-900 dark:text-slate-100">
                {{ stageText }}
              </p>
              <span
                v-if="pendingApproval?.tool_name"
                data-testid="approval-tool-name"
                class="rounded-full bg-amber-500/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-amber-800 ring-1 ring-amber-500/40 dark:bg-amber-500/20 dark:text-amber-200 dark:ring-amber-400/40"
              >
                {{ pendingApproval.tool_name }}
              </span>
              <span
                v-if="activeTurnId && elapsedLabel"
                class="font-mono text-[11px] text-amber-700/80 dark:text-amber-200/80"
              >
                {{ elapsedLabel }}
              </span>
            </div>

            <p
              v-if="pendingApproval"
              data-testid="approval-summary"
              class="m-0 mt-1 text-xs text-amber-800/90 dark:text-amber-100/90"
            >
              {{ pendingApproval.action_summary }}
            </p>

            <div
              v-if="!hasApproval && (retryAvailable || actionLabel)"
              class="mt-2.5 flex items-center justify-center gap-2"
            >
              <button
                v-if="retryAvailable"
                type="button"
                data-testid="stage-retry-btn"
                class="rounded-lg bg-rose-500/15 px-3.5 py-1.5 text-xs font-semibold text-rose-700 ring-1 ring-rose-500/40 hover:bg-rose-500/25 dark:bg-rose-500/20 dark:text-rose-100 dark:ring-rose-400/40 dark:hover:bg-rose-500/30"
                @click="emit('retry')"
              >
                Retry
              </button>
              <button
                v-else-if="actionLabel"
                type="button"
                data-testid="stage-action-btn"
                class="rounded-lg bg-amber-500/15 px-3.5 py-1.5 text-xs font-semibold text-amber-800 ring-1 ring-amber-500/50 hover:bg-amber-500/25 dark:bg-amber-500/20 dark:text-amber-100 dark:ring-amber-400/50 dark:hover:bg-amber-500/30"
                @click="emit('action')"
              >
                {{ actionLabel }}
              </button>
            </div>
          </div>

          <ApprovalGateCard
            v-if="pendingApproval"
            :approval="pendingApproval"
            @approve="emit('approve', $event)"
            @reject="emit('reject', $event)"
          />
        </div>
      </template>

      <template v-else>
        <div class="flex h-[84px] w-[92px] items-end justify-center drop-shadow-md">
          <img
            :src="spriteUrl"
            :alt="`Purrcy ${mascotState}`"
            width="92"
            height="92"
            class="h-[92px] w-[92px] object-contain"
            :class="{ 'mascot-animated': isAnimated }"
          >
        </div>

        <div
          class="inline-flex max-w-full items-center gap-2 rounded-full border px-3.5 py-1.5 text-xs font-semibold text-slate-900 shadow-lg backdrop-blur-md dark:text-slate-100"
          :class="accentClasses"
        >
          <span
            class="h-2 w-2 shrink-0 rounded-full"
            :class="{
              'bg-emerald-500 dark:bg-emerald-400': mascotState !== 'alert' && mascotState !== 'embarrassed',
              'bg-amber-500 dark:bg-amber-400': mascotState === 'alert',
              'bg-rose-500 dark:bg-rose-400': mascotState === 'embarrassed',
            }"
          />
          <span class="truncate">{{ stageText }}</span>
          <span
            v-if="activeTurnId && elapsedLabel"
            class="shrink-0 font-mono text-[11px] text-emerald-700 dark:text-emerald-300"
          >
            {{ elapsedLabel }}
          </span>
          <button
            v-if="activeTurnId"
            type="button"
            class="ml-1 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-slate-200 text-xs text-slate-700 hover:bg-slate-300 dark:bg-slate-700/80 dark:text-slate-100 dark:hover:bg-slate-600"
            aria-label="Cancel turn"
            @click="emit('cancel')"
          >
            ×
          </button>
        </div>
      </template>
    </div>

    <!-- Companion Shelf Dock (flush docked full-width shelf with top-aligned mascot column) -->
    <section
      v-else-if="layout === 'dock'"
      data-stage-layout="dock"
      class="stage-transition pointer-events-auto mx-auto flex w-full max-w-3xl items-start gap-4 rounded-t-2xl border border-b-0 px-4 py-3.5 shadow-lg backdrop-blur-md"
      :class="accentClasses"
      :hidden="!visible"
      role="status"
      aria-live="polite"
    >
      <div class="flex h-20 w-20 shrink-0 items-start justify-center rounded-2xl border border-slate-200 bg-slate-100/80 p-1 dark:border-slate-700/60 dark:bg-slate-950/50">
        <img
          :src="spriteUrl"
          :alt="`Purrcy ${mascotState}`"
          width="76"
          height="76"
          class="h-[76px] w-[76px] object-contain"
          :class="{ 'mascot-animated': isAnimated }"
        >
      </div>

      <div class="flex min-w-0 flex-1 flex-col gap-1.5">
        <div class="flex items-center gap-2">
          <span class="rounded-md bg-slate-100 px-2 py-0.5 font-mono text-[11px] font-semibold uppercase tracking-wider text-emerald-700 dark:bg-slate-800 dark:text-emerald-300">
            {{ mascotState }}
          </span>
          <span
            v-if="pendingApproval?.tool_name"
            data-testid="approval-tool-name"
            class="rounded bg-amber-500/15 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-amber-800 ring-1 ring-amber-500/40 dark:bg-amber-500/20 dark:text-amber-200 dark:ring-amber-400/40"
          >
            {{ pendingApproval.tool_name }}
          </span>
          <span
            v-if="activeTurnId && elapsedLabel"
            class="font-mono text-xs text-slate-500 dark:text-slate-400"
          >
            {{ elapsedLabel }}
          </span>
          <button
            v-if="activeTurnId && !hasApproval"
            type="button"
            class="ml-auto rounded-lg bg-slate-200 px-2.5 py-1 text-xs font-semibold text-slate-700 hover:bg-slate-300 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
            @click="emit('cancel')"
          >
            Stop
          </button>
          <button
            v-else-if="!hasApproval && retryAvailable"
            type="button"
            data-testid="stage-retry-btn"
            class="ml-auto rounded-lg bg-rose-500/15 px-2.5 py-1 text-xs font-semibold text-rose-700 ring-1 ring-rose-500/40 hover:bg-rose-500/25 dark:bg-rose-500/20 dark:text-rose-100 dark:ring-rose-400/40 dark:hover:bg-rose-500/30"
            @click="emit('retry')"
          >
            Retry
          </button>
          <button
            v-else-if="!hasApproval && actionLabel"
            type="button"
            data-testid="stage-action-btn"
            class="ml-auto rounded-lg bg-amber-500/15 px-2.5 py-1 text-xs font-semibold text-amber-800 ring-1 ring-amber-500/50 hover:bg-amber-500/25 dark:bg-amber-500/20 dark:text-amber-100 dark:ring-amber-400/50 dark:hover:bg-amber-500/30"
            @click="emit('action')"
          >
            {{ actionLabel }}
          </button>
        </div>

        <p class="m-0 text-sm font-medium text-slate-900 dark:text-slate-100">
          {{ stageText }}
        </p>

        <ApprovalGateCard
          v-if="pendingApproval"
          :approval="pendingApproval"
          show-summary
          class="pt-0.5"
          @approve="emit('approve', $event)"
          @reject="emit('reject', $event)"
        />
      </div>
    </section>

    <!-- Anchored Floating Pill (80-84px peeking mascot) -->
    <div
      v-else
      data-stage-layout="pill"
      class="stage-transition pointer-events-auto mx-auto flex w-full max-w-xl flex-col gap-2.5 rounded-2xl border px-3.5 py-2 shadow-lg backdrop-blur-md"
      :class="accentClasses"
      :hidden="!visible"
      role="status"
      aria-live="polite"
    >
      <div class="flex items-center gap-3">
        <div class="relative h-[52px] w-[82px] shrink-0">
          <img
            :src="spriteUrl"
            :alt="`Purrcy ${mascotState}`"
            width="84"
            height="84"
            class="pointer-events-none absolute -bottom-1 -left-2 h-[84px] w-[84px] object-contain drop-shadow-md"
            :class="{ 'mascot-animated': isAnimated }"
          >
        </div>

        <div class="min-w-0 flex-1">
          <div class="flex flex-wrap items-center gap-2">
            <span class="truncate text-sm font-semibold text-slate-900 dark:text-slate-100">
              {{ stageText }}
            </span>
            <span
              v-if="pendingApproval?.tool_name"
              data-testid="approval-tool-name"
              class="rounded bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-amber-800 ring-1 ring-amber-500/40 dark:bg-amber-500/20 dark:text-amber-200 dark:ring-amber-400/40"
            >
              {{ pendingApproval.tool_name }}
            </span>
            <span
              v-if="activeTurnId && elapsedLabel"
              class="shrink-0 rounded-full bg-emerald-100 px-2 py-0.5 font-mono text-[11px] text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300"
            >
              {{ elapsedLabel }}
            </span>
          </div>
          <p
            v-if="pendingApproval"
            data-testid="approval-summary"
            class="m-0 mt-0.5 truncate text-xs text-amber-800/90 dark:text-amber-100/90"
          >
            {{ pendingApproval.action_summary }}
          </p>
        </div>

        <button
          v-if="activeTurnId && !hasApproval"
          type="button"
          class="shrink-0 rounded-lg bg-slate-200 px-2.5 py-1 text-xs font-semibold text-slate-700 hover:bg-slate-300 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
          @click="emit('cancel')"
        >
          Stop
        </button>
        <button
          v-else-if="!hasApproval && retryAvailable"
          type="button"
          data-testid="stage-retry-btn"
          class="shrink-0 rounded-lg bg-rose-500/15 px-2.5 py-1 text-xs font-semibold text-rose-700 ring-1 ring-rose-500/40 hover:bg-rose-500/25 dark:bg-rose-500/20 dark:text-rose-100 dark:ring-rose-400/40 dark:hover:bg-rose-500/30"
          @click="emit('retry')"
        >
          Retry
        </button>
        <button
          v-else-if="!hasApproval && actionLabel"
          type="button"
          data-testid="stage-action-btn"
          class="shrink-0 rounded-lg bg-amber-500/15 px-2.5 py-1 text-xs font-semibold text-amber-800 ring-1 ring-amber-500/50 hover:bg-amber-500/25 dark:bg-amber-500/20 dark:text-amber-100 dark:ring-amber-400/50 dark:hover:bg-amber-500/30"
          @click="emit('action')"
        >
          {{ actionLabel }}
        </button>
      </div>

      <ApprovalGateCard
        v-if="pendingApproval"
        :approval="pendingApproval"
        class="pb-1"
        @approve="emit('approve', $event)"
        @reject="emit('reject', $event)"
      />
    </div>
  </div>
</template>
