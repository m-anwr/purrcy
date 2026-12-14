<script setup lang="ts">
import { computed } from 'vue'
import type { MascotState, PendingApprovalSnapshot } from '../types/generated/types.gen'
import type { StageLayout } from '../utils/stageLayout'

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
      return 'border-amber-500/50 bg-amber-950/40'
    case 'embarrassed':
      return 'border-rose-500/50 bg-rose-950/40'
    case 'completed':
      return 'border-emerald-500/50 bg-emerald-950/40'
    default:
      return 'border-slate-700/80 bg-slate-900/95'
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
    <!-- Peeking Center Stage (default, collapses into compact horizontal header on Approval Gate or retry) -->
    <div
      v-if="layout === 'center'"
      data-stage-layout="center"
      :data-stage-compact="isCompactCenter ? 'true' : 'false'"
      class="stage-transition pointer-events-auto mx-auto flex w-full"
      :class="
        isCompactCenter
          ? [
              hasApproval ? 'max-w-lg flex-col gap-2.5' : 'max-w-md flex-row items-center gap-3',
              'rounded-2xl border px-3.5 py-2.5 shadow-lg backdrop-blur-md',
              accentClasses,
            ]
          : 'max-w-md flex-col items-center gap-1.5'
      "
      :hidden="!visible"
      role="status"
      aria-live="polite"
    >
      <template v-if="isCompactCenter">
        <div
          class="flex items-center gap-3"
          :class="hasApproval ? 'w-full' : 'min-w-0 flex-1'"
        >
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
              <p class="m-0 text-xs font-semibold text-slate-100">
                {{ stageText }}
              </p>
              <span
                v-if="pendingApproval?.tool_name"
                data-testid="approval-tool-name"
                class="rounded bg-amber-500/20 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-amber-200 ring-1 ring-amber-400/40"
              >
                {{ pendingApproval.tool_name }}
              </span>
              <span
                v-if="activeTurnId && elapsedLabel"
                class="ml-auto shrink-0 font-mono text-[11px] text-amber-200/80"
              >
                {{ elapsedLabel }}
              </span>
            </div>
            <p
              v-if="pendingApproval"
              data-testid="approval-summary"
              class="m-0 mt-0.5 truncate text-xs text-amber-100/90"
            >
              {{ pendingApproval.action_summary }}
            </p>
          </div>

          <button
            v-if="!hasApproval && retryAvailable"
            type="button"
            data-testid="stage-retry-btn"
            class="shrink-0 rounded-lg bg-rose-500/20 px-3 py-1.5 text-xs font-semibold text-rose-100 ring-1 ring-rose-400/40 hover:bg-rose-500/30"
            @click="emit('retry')"
          >
            Retry
          </button>
          <button
            v-else-if="!hasApproval && actionLabel"
            type="button"
            data-testid="stage-action-btn"
            class="shrink-0 rounded-lg bg-amber-500/20 px-3 py-1.5 text-xs font-semibold text-amber-100 ring-1 ring-amber-400/50 hover:bg-amber-500/30"
            @click="emit('action')"
          >
            {{ actionLabel }}
          </button>
        </div>

        <div
          v-if="pendingApproval"
          data-testid="approval-gate-card"
          class="flex w-full flex-col gap-2"
        >
          <pre
            data-testid="approval-detail"
            class="m-0 max-h-32 overflow-auto whitespace-pre-wrap break-all rounded-lg border border-amber-500/30 bg-slate-950/80 p-2 font-mono text-[11px] leading-relaxed text-slate-200"
          >{{ pendingApproval.detail }}</pre>
          <div class="flex items-center justify-end gap-2">
            <button
              type="button"
              data-testid="approval-reject-btn"
              class="rounded-lg bg-slate-800/90 px-3 py-1.5 text-xs font-semibold text-slate-200 ring-1 ring-slate-600/70 hover:bg-slate-700"
              @click="emit('reject', pendingApproval.approval_id)"
            >
              Reject
            </button>
            <button
              type="button"
              data-testid="approval-approve-btn"
              class="rounded-lg bg-emerald-500/25 px-3 py-1.5 text-xs font-semibold text-emerald-100 ring-1 ring-emerald-400/50 hover:bg-emerald-500/35"
              @click="emit('approve', pendingApproval.approval_id)"
            >
              Approve
            </button>
          </div>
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
          class="inline-flex max-w-full items-center gap-2 rounded-full border px-3.5 py-1.5 text-xs font-semibold text-slate-100 shadow-lg backdrop-blur-md"
          :class="accentClasses"
        >
          <span
            class="h-2 w-2 shrink-0 rounded-full"
            :class="{
              'bg-emerald-400': mascotState !== 'alert' && mascotState !== 'embarrassed',
              'bg-amber-400': mascotState === 'alert',
              'bg-rose-400': mascotState === 'embarrassed',
            }"
          />
          <span class="truncate">{{ stageText }}</span>
          <span
            v-if="activeTurnId && elapsedLabel"
            class="shrink-0 font-mono text-[11px] text-emerald-300"
          >
            {{ elapsedLabel }}
          </span>
          <button
            v-if="activeTurnId"
            type="button"
            class="ml-1 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-slate-700/80 text-xs text-slate-100 hover:bg-slate-600"
            aria-label="Cancel turn"
            @click="emit('cancel')"
          >
            ×
          </button>
        </div>
      </template>
    </div>

    <!-- Companion Shelf Dock (top-aligned mascot) -->
    <section
      v-else-if="layout === 'dock'"
      data-stage-layout="dock"
      class="stage-transition pointer-events-auto mx-auto flex w-full max-w-2xl items-start gap-3.5 rounded-t-2xl border border-b-0 px-4 py-3 shadow-lg backdrop-blur-md"
      :class="accentClasses"
      :hidden="!visible"
      role="status"
      aria-live="polite"
    >
      <div class="flex h-20 w-20 shrink-0 items-start justify-center rounded-2xl border border-slate-700/60 bg-slate-950/50 p-1">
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
          <span class="rounded-md bg-slate-800 px-2 py-0.5 font-mono text-[11px] font-semibold uppercase tracking-wider text-emerald-300">
            {{ mascotState }}
          </span>
          <span
            v-if="pendingApproval?.tool_name"
            data-testid="approval-tool-name"
            class="rounded bg-amber-500/20 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-amber-200 ring-1 ring-amber-400/40"
          >
            {{ pendingApproval.tool_name }}
          </span>
          <span
            v-if="activeTurnId && elapsedLabel"
            class="font-mono text-xs text-slate-400"
          >
            {{ elapsedLabel }}
          </span>
          <button
            v-if="activeTurnId && !hasApproval"
            type="button"
            class="ml-auto rounded-lg bg-slate-800 px-2.5 py-1 text-xs font-semibold text-slate-200 hover:bg-slate-700"
            @click="emit('cancel')"
          >
            Stop
          </button>
          <button
            v-else-if="!hasApproval && retryAvailable"
            type="button"
            data-testid="stage-retry-btn"
            class="ml-auto rounded-lg bg-rose-500/20 px-2.5 py-1 text-xs font-semibold text-rose-100 ring-1 ring-rose-400/40 hover:bg-rose-500/30"
            @click="emit('retry')"
          >
            Retry
          </button>
          <button
            v-else-if="!hasApproval && actionLabel"
            type="button"
            data-testid="stage-action-btn"
            class="ml-auto rounded-lg bg-amber-500/20 px-2.5 py-1 text-xs font-semibold text-amber-100 ring-1 ring-amber-400/50 hover:bg-amber-500/30"
            @click="emit('action')"
          >
            {{ actionLabel }}
          </button>
        </div>

        <p class="m-0 text-sm font-medium text-slate-100">
          {{ stageText }}
        </p>

        <div
          v-if="pendingApproval"
          data-testid="approval-gate-card"
          class="flex flex-col gap-2 pt-0.5"
        >
          <p
            data-testid="approval-summary"
            class="m-0 text-xs text-amber-100/90"
          >
            {{ pendingApproval.action_summary }}
          </p>
          <pre
            data-testid="approval-detail"
            class="m-0 max-h-32 overflow-auto whitespace-pre-wrap break-all rounded-lg border border-amber-500/30 bg-slate-950/80 p-2 font-mono text-[11px] leading-relaxed text-slate-200"
          >{{ pendingApproval.detail }}</pre>
          <div class="flex items-center justify-end gap-2">
            <button
              type="button"
              data-testid="approval-reject-btn"
              class="rounded-lg bg-slate-800/90 px-3 py-1.5 text-xs font-semibold text-slate-200 ring-1 ring-slate-600/70 hover:bg-slate-700"
              @click="emit('reject', pendingApproval.approval_id)"
            >
              Reject
            </button>
            <button
              type="button"
              data-testid="approval-approve-btn"
              class="rounded-lg bg-emerald-500/25 px-3 py-1.5 text-xs font-semibold text-emerald-100 ring-1 ring-emerald-400/50 hover:bg-emerald-500/35"
              @click="emit('approve', pendingApproval.approval_id)"
            >
              Approve
            </button>
          </div>
        </div>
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
        <div class="relative h-[56px] w-[82px] shrink-0">
          <img
            :src="spriteUrl"
            :alt="`Purrcy ${mascotState}`"
            width="82"
            height="82"
            class="pointer-events-none absolute -bottom-1 left-0 h-[82px] w-[82px] object-contain"
            :class="{ 'mascot-animated': isAnimated }"
          >
        </div>

        <div class="min-w-0 flex-1">
          <div class="flex flex-wrap items-center gap-2">
            <span class="truncate text-sm font-semibold text-slate-100">
              {{ stageText }}
            </span>
            <span
              v-if="pendingApproval?.tool_name"
              data-testid="approval-tool-name"
              class="rounded bg-amber-500/20 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-amber-200 ring-1 ring-amber-400/40"
            >
              {{ pendingApproval.tool_name }}
            </span>
            <span
              v-if="activeTurnId && elapsedLabel"
              class="shrink-0 rounded-full bg-emerald-950 px-2 py-0.5 font-mono text-[11px] text-emerald-300"
            >
              {{ elapsedLabel }}
            </span>
          </div>
          <p
            v-if="pendingApproval"
            data-testid="approval-summary"
            class="m-0 mt-0.5 truncate text-xs text-amber-100/90"
          >
            {{ pendingApproval.action_summary }}
          </p>
        </div>

        <button
          v-if="activeTurnId && !hasApproval"
          type="button"
          class="shrink-0 rounded-lg bg-slate-800 px-2.5 py-1 text-xs font-semibold text-slate-200 hover:bg-slate-700"
          @click="emit('cancel')"
        >
          Stop
        </button>
        <button
          v-else-if="!hasApproval && retryAvailable"
          type="button"
          data-testid="stage-retry-btn"
          class="shrink-0 rounded-lg bg-rose-500/20 px-2.5 py-1 text-xs font-semibold text-rose-100 ring-1 ring-rose-400/40 hover:bg-rose-500/30"
          @click="emit('retry')"
        >
          Retry
        </button>
        <button
          v-else-if="!hasApproval && actionLabel"
          type="button"
          data-testid="stage-action-btn"
          class="shrink-0 rounded-lg bg-amber-500/20 px-2.5 py-1 text-xs font-semibold text-amber-100 ring-1 ring-amber-400/50 hover:bg-amber-500/30"
          @click="emit('action')"
        >
          {{ actionLabel }}
        </button>
      </div>

      <div
        v-if="pendingApproval"
        data-testid="approval-gate-card"
        class="flex w-full flex-col gap-2 pb-1"
      >
        <pre
          data-testid="approval-detail"
          class="m-0 max-h-32 overflow-auto whitespace-pre-wrap break-all rounded-lg border border-amber-500/30 bg-slate-950/80 p-2 font-mono text-[11px] leading-relaxed text-slate-200"
        >{{ pendingApproval.detail }}</pre>
        <div class="flex items-center justify-end gap-2">
          <button
            type="button"
            data-testid="approval-reject-btn"
            class="rounded-lg bg-slate-800/90 px-3 py-1.5 text-xs font-semibold text-slate-200 ring-1 ring-slate-600/70 hover:bg-slate-700"
            @click="emit('reject', pendingApproval.approval_id)"
          >
            Reject
          </button>
          <button
            type="button"
            data-testid="approval-approve-btn"
            class="rounded-lg bg-emerald-500/25 px-3 py-1.5 text-xs font-semibold text-emerald-100 ring-1 ring-emerald-400/50 hover:bg-emerald-500/35"
            @click="emit('approve', pendingApproval.approval_id)"
          >
            Approve
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
