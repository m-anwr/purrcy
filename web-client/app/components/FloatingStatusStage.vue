<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type {
  BackgroundTaskSnapshot,
  MascotState,
  PendingApprovalSnapshot,
} from '../types/generated/types.gen'
import type { StageLayout } from '../utils/stageLayout'
import ApprovalGateCard from './ApprovalGateCard.vue'
import BackgroundTaskTray from './BackgroundTaskTray.vue'

const props = withDefaults(
  defineProps<{
    layout: StageLayout
    visible: boolean
    mascotState: MascotState
    stageText: string
    spriteUrl: string
    activeTurnId: string | null
    canMoveToBackground?: boolean
    elapsedLabel?: string
    retryAvailable?: boolean
    actionLabel?: string
    pendingApproval?: PendingApprovalSnapshot | null
    pendingApprovals?: PendingApprovalSnapshot[]
    activeBackgroundTasks?: BackgroundTaskSnapshot[]
  }>(),
  {
    canMoveToBackground: false,
    elapsedLabel: '',
    retryAvailable: false,
    actionLabel: '',
    pendingApproval: null,
    pendingApprovals: () => [],
    activeBackgroundTasks: () => [],
  },
)

const emit = defineEmits<{
  cancel: []
  moveToBackground: []
  retry: []
  action: []
  approve: [approvalId: string]
  approveSiteTask: [approvalId: string]
  approveStanding: [approvalId: string]
  approveTask: [approvalId: string]
  reject: [approvalId: string]
  handoffAction: [approvalId: string, action: 'open_workstation' | 'resume' | 'cancel']
  cancelBackgroundTask: [taskId: string]
  inspectBackgroundTask: [taskId: string]
}>()

const backgroundDrawerOpen = ref(false)

const approvalQueue = computed(() =>
  props.pendingApprovals.length > 0
    ? props.pendingApprovals
    : props.pendingApproval
      ? [props.pendingApproval]
      : [],
)
const activeApproval = computed(() => approvalQueue.value[0] ?? null)
const approvalQueueCount = computed(() => approvalQueue.value.length)
const hasApproval = computed(() => Boolean(activeApproval.value))
const backgroundTaskCount = computed(() => props.activeBackgroundTasks.length)
const showBackgroundTray = computed(
  () => backgroundDrawerOpen.value && backgroundTaskCount.value > 0,
)

watch(backgroundTaskCount, (count) => {
  if (count === 0) {
    backgroundDrawerOpen.value = false
  }
})

function toggleBackgroundDrawer(): void {
  if (backgroundTaskCount.value === 0) {
    backgroundDrawerOpen.value = false
    return
  }
  backgroundDrawerOpen.value = !backgroundDrawerOpen.value
}

const effectiveLayout = computed<StageLayout>(() => {
  if (
    !props.activeTurnId
    && backgroundTaskCount.value > 0
    && !props.retryAvailable
    && !props.actionLabel
  ) {
    return 'pill'
  }
  return props.layout
})

const isCompactCenter = computed(
  () =>
    effectiveLayout.value === 'center'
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
      return 'border-warning/60 bg-default/95'
    case 'embarrassed':
      return 'border-error/60 bg-default/95'
    case 'completed':
      return 'border-primary/60 bg-default/95'
    default:
      return 'border-default bg-default/95'
  }
})
</script>

<template>
  <div
    class="pointer-events-none w-full"
    :class="effectiveLayout === 'dock' ? 'pb-0' : 'pb-2'"
    style="
      padding-left: max(0.75rem, env(safe-area-inset-left));
      padding-right: max(0.75rem, env(safe-area-inset-right));
    "
  >
    <!-- Peeking Center Stage (default: centered peeking mascot on sm+, collapses to compact horizontal header on mobile) -->
    <div
      v-if="effectiveLayout === 'center'"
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
                <p class="m-0 text-xs font-semibold text-highlighted">
                  {{ stageText }}
                </p>
                <span
                  v-if="activeApproval?.background_task_title"
                  class="rounded bg-primary/15 px-1.5 py-0.5 text-[10px] font-semibold text-primary ring-1 ring-primary/30"
                >
                  {{ activeApproval.background_task_title }}
                </span>
                <span
                  v-if="activeApproval?.tool_name"
                  class="rounded bg-warning/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-warning ring-1 ring-warning/40"
                >
                  {{ activeApproval.tool_name }}
                </span>
                <span
                  v-if="approvalQueueCount > 1"
                  class="rounded-full bg-elevated px-1.5 py-0.5 font-mono text-[10px] font-semibold text-muted ring-1 ring-default"
                >
                  1 of {{ approvalQueueCount }}
                </span>
                <button
                  v-if="activeTurnId && backgroundTaskCount > 0"
                  type="button"
                  :aria-expanded="showBackgroundTray"
                  class="rounded-full bg-primary/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-primary ring-1 ring-primary/30 hover:bg-primary/25"
                  @click="toggleBackgroundDrawer"
                >
                  +{{ backgroundTaskCount }} bg
                </button>
                <span
                  v-if="activeTurnId && elapsedLabel"
                  class="ml-auto shrink-0 font-mono text-[11px] text-warning"
                >
                  {{ elapsedLabel }}
                </span>
              </div>
              <p
                v-if="activeApproval"
                class="m-0 mt-0.5 truncate text-xs text-warning"
              >
                {{ activeApproval.action_summary }}
              </p>
            </div>

            <button
              v-if="activeTurnId && canMoveToBackground && !hasApproval"
              type="button"
              aria-label="Move to background"
              title="Move to background"
              class="inline-flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary/15 text-primary ring-1 ring-primary/30 hover:bg-primary/25"
              @click="emit('moveToBackground')"
            >
              <UIcon
                name="i-lucide-picture-in-picture-2"
                class="size-4"
              />
            </button>
            <button
              v-if="!hasApproval && retryAvailable"
              type="button"
              class="shrink-0 rounded-lg bg-error/15 px-3 py-1.5 text-xs font-semibold text-error ring-1 ring-error/40 hover:bg-error/25"
              @click="emit('retry')"
            >
              Retry
            </button>
            <button
              v-else-if="!hasApproval && actionLabel"
              type="button"
              class="shrink-0 rounded-lg bg-warning/15 px-3 py-1.5 text-xs font-semibold text-warning ring-1 ring-warning/50 hover:bg-warning/25"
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
                  'bg-warning': mascotState === 'alert',
                  'bg-error': mascotState === 'embarrassed',
                  'bg-primary': mascotState !== 'alert' && mascotState !== 'embarrassed',
                }"
              />
              <p class="m-0 text-sm font-semibold text-highlighted">
                {{ stageText }}
              </p>
              <span
                v-if="activeApproval?.background_task_title"
                data-testid="approval-task-title"
                class="rounded-full bg-primary/15 px-2 py-0.5 text-[11px] font-semibold text-primary ring-1 ring-primary/30"
              >
                {{ activeApproval.background_task_title }}
              </span>
              <span
                v-if="activeApproval?.tool_name"
                data-testid="approval-tool-name"
                class="rounded-full bg-warning/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-warning ring-1 ring-warning/40"
              >
                {{ activeApproval.tool_name }}
              </span>
              <span
                v-if="approvalQueueCount > 1"
                data-testid="approval-queue-count"
                class="rounded-full bg-elevated px-2 py-0.5 font-mono text-[11px] font-semibold text-muted ring-1 ring-default"
              >
                1 of {{ approvalQueueCount }}
              </span>
              <button
                v-if="activeTurnId && backgroundTaskCount > 0"
                type="button"
                data-testid="background-count-badge"
                :aria-expanded="showBackgroundTray"
                class="rounded-full bg-primary/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-primary ring-1 ring-primary/30 hover:bg-primary/25"
                @click="toggleBackgroundDrawer"
              >
                +{{ backgroundTaskCount }} bg
              </button>
              <span
                v-if="activeTurnId && elapsedLabel"
                class="font-mono text-[11px] text-warning"
              >
                {{ elapsedLabel }}
              </span>
            </div>

            <p
              v-if="activeApproval"
              data-testid="approval-summary"
              class="m-0 mt-1 text-xs text-warning"
            >
              {{ activeApproval.action_summary }}
            </p>

            <div
              v-if="!hasApproval && ((activeTurnId && canMoveToBackground) || retryAvailable || actionLabel)"
              class="mt-2.5 flex items-center justify-center gap-2"
            >
              <button
                v-if="activeTurnId && canMoveToBackground"
                type="button"
                data-testid="move-to-background-btn"
                aria-label="Move to background"
                title="Move to background"
                class="inline-flex size-8 items-center justify-center rounded-lg bg-primary/15 text-primary ring-1 ring-primary/30 hover:bg-primary/25"
                @click="emit('moveToBackground')"
              >
                <UIcon
                  name="i-lucide-picture-in-picture-2"
                  class="size-4"
                />
              </button>
              <button
                v-if="!hasApproval && retryAvailable"
                type="button"
                data-testid="stage-retry-btn"
                class="rounded-lg bg-error/15 px-3.5 py-1.5 text-xs font-semibold text-error ring-1 ring-error/40 hover:bg-error/25"
                @click="emit('retry')"
              >
                Retry
              </button>
              <button
                v-else-if="!hasApproval && actionLabel"
                type="button"
                data-testid="stage-action-btn"
                class="rounded-lg bg-warning/15 px-3.5 py-1.5 text-xs font-semibold text-warning ring-1 ring-warning/50 hover:bg-warning/25"
                @click="emit('action')"
              >
                {{ actionLabel }}
              </button>
            </div>
          </div>

          <ApprovalGateCard
            v-if="activeApproval"
            :approval="activeApproval"
            @approve="emit('approve', $event)"
            @approve-site-task="emit('approveSiteTask', $event)"
            @approve-standing="emit('approveStanding', $event)"
            @approve-task="emit('approveTask', $event)"
            @reject="emit('reject', $event)"
            @handoff-action="(id, action) => emit('handoffAction', id, action)"
          />

          <BackgroundTaskTray
            v-if="showBackgroundTray"
            :tasks="activeBackgroundTasks"
            @cancel-task="emit('cancelBackgroundTask', $event)"
            @inspect-task="emit('inspectBackgroundTask', $event)"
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
          class="inline-flex max-w-full items-center gap-2 rounded-full border px-3.5 py-1.5 text-xs font-semibold text-highlighted shadow-lg backdrop-blur-md"
          :class="accentClasses"
        >
          <span
            class="h-2 w-2 shrink-0 rounded-full"
            :class="{
              'bg-primary': mascotState !== 'alert' && mascotState !== 'embarrassed',
              'bg-warning': mascotState === 'alert',
              'bg-error': mascotState === 'embarrassed',
            }"
          />
          <span class="truncate">{{ stageText }}</span>
          <button
            v-if="activeTurnId && backgroundTaskCount > 0"
            type="button"
            data-testid="background-count-badge"
            :aria-expanded="showBackgroundTray"
            class="shrink-0 rounded-full bg-primary/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-primary ring-1 ring-primary/30 hover:bg-primary/25"
            @click="toggleBackgroundDrawer"
          >
            +{{ backgroundTaskCount }} bg
          </button>
          <span
            v-if="activeTurnId && elapsedLabel"
            class="shrink-0 font-mono text-[11px] text-primary"
          >
            {{ elapsedLabel }}
          </span>
          <button
            v-if="activeTurnId && canMoveToBackground && !hasApproval"
            type="button"
            data-testid="move-to-background-btn"
            aria-label="Move to background"
            title="Move to background"
            class="inline-flex size-6 shrink-0 items-center justify-center rounded-full bg-primary/15 text-primary ring-1 ring-primary/30 hover:bg-primary/25"
            @click="emit('moveToBackground')"
          >
            <UIcon
              name="i-lucide-picture-in-picture-2"
              class="size-3.5"
            />
          </button>
          <button
            v-if="activeTurnId"
            type="button"
            class="inline-flex size-6 shrink-0 items-center justify-center rounded-full bg-elevated text-default hover:bg-accented"
            aria-label="Cancel turn"
            title="Stop"
            @click="emit('cancel')"
          >
            <UIcon
              name="i-lucide-square"
              class="size-3 fill-current"
            />
          </button>
        </div>

        <div
          v-if="showBackgroundTray"
          class="w-full rounded-2xl border px-3 py-2 shadow-lg backdrop-blur-md"
          :class="accentClasses"
        >
          <BackgroundTaskTray
            :tasks="activeBackgroundTasks"
            @cancel-task="emit('cancelBackgroundTask', $event)"
            @inspect-task="emit('inspectBackgroundTask', $event)"
          />
        </div>
      </template>
    </div>

    <!-- Companion Shelf Dock (flush docked full-width shelf with top-aligned mascot column) -->
    <section
      v-else-if="effectiveLayout === 'dock'"
      data-stage-layout="dock"
      class="stage-transition pointer-events-auto mx-auto flex w-full max-w-3xl items-start gap-4 rounded-t-2xl border border-b-0 px-4 py-3.5 shadow-lg backdrop-blur-md"
      :class="accentClasses"
      :hidden="!visible"
      role="status"
      aria-live="polite"
    >
      <div class="flex h-20 w-20 shrink-0 items-start justify-center rounded-2xl border border-default bg-elevated/80 p-1">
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
          <span class="rounded-md bg-elevated px-2 py-0.5 font-mono text-[11px] font-semibold uppercase tracking-wider text-primary">
            {{ mascotState }}
          </span>
          <span
            v-if="activeApproval?.background_task_title"
            data-testid="approval-task-title"
            class="rounded bg-primary/15 px-1.5 py-0.5 text-[11px] font-semibold text-primary ring-1 ring-primary/30"
          >
            {{ activeApproval.background_task_title }}
          </span>
          <span
            v-if="activeApproval?.tool_name"
            data-testid="approval-tool-name"
            class="rounded bg-warning/15 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-warning ring-1 ring-warning/40"
          >
            {{ activeApproval.tool_name }}
          </span>
          <span
            v-if="approvalQueueCount > 1"
            data-testid="approval-queue-count"
            class="rounded-full bg-elevated px-2 py-0.5 font-mono text-[11px] font-semibold text-muted ring-1 ring-default"
          >
            1 of {{ approvalQueueCount }}
          </span>
          <button
            v-if="activeTurnId && backgroundTaskCount > 0"
            type="button"
            data-testid="background-count-badge"
            :aria-expanded="showBackgroundTray"
            class="rounded-full bg-primary/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-primary ring-1 ring-primary/30 hover:bg-primary/25"
            @click="toggleBackgroundDrawer"
          >
            +{{ backgroundTaskCount }} bg
          </button>
          <span
            v-if="activeTurnId && elapsedLabel"
            class="font-mono text-xs text-muted"
          >
            {{ elapsedLabel }}
          </span>
          <div class="ml-auto flex shrink-0 items-center gap-1.5">
            <button
              v-if="activeTurnId && canMoveToBackground && !hasApproval"
              type="button"
              data-testid="move-to-background-btn"
              aria-label="Move to background"
              title="Move to background"
              class="inline-flex size-7 items-center justify-center rounded-lg bg-primary/15 text-primary ring-1 ring-primary/30 hover:bg-primary/25"
              @click="emit('moveToBackground')"
            >
              <UIcon
                name="i-lucide-picture-in-picture-2"
                class="size-4"
              />
            </button>
            <button
              v-if="activeTurnId && !hasApproval"
              type="button"
              aria-label="Stop"
              title="Stop"
              class="inline-flex size-7 items-center justify-center rounded-lg bg-elevated text-default hover:bg-accented"
              @click="emit('cancel')"
            >
              <UIcon
                name="i-lucide-square"
                class="size-3.5 fill-current"
              />
            </button>
            <button
              v-else-if="!hasApproval && retryAvailable"
              type="button"
              data-testid="stage-retry-btn"
              class="rounded-lg bg-error/15 px-2.5 py-1 text-xs font-semibold text-error ring-1 ring-error/40 hover:bg-error/25"
              @click="emit('retry')"
            >
              Retry
            </button>
            <button
              v-else-if="!hasApproval && actionLabel"
              type="button"
              data-testid="stage-action-btn"
              class="rounded-lg bg-warning/15 px-2.5 py-1 text-xs font-semibold text-warning ring-1 ring-warning/50 hover:bg-warning/25"
              @click="emit('action')"
            >
              {{ actionLabel }}
            </button>
          </div>
        </div>

        <p class="m-0 text-sm font-medium text-highlighted">
          {{ stageText }}
        </p>

        <ApprovalGateCard
          v-if="activeApproval"
          :approval="activeApproval"
          show-summary
          class="pt-0.5"
          @approve="emit('approve', $event)"
          @approve-site-task="emit('approveSiteTask', $event)"
          @approve-standing="emit('approveStanding', $event)"
          @approve-task="emit('approveTask', $event)"
          @reject="emit('reject', $event)"
          @handoff-action="(id, action) => emit('handoffAction', id, action)"
        />

        <BackgroundTaskTray
          v-if="showBackgroundTray"
          :tasks="activeBackgroundTasks"
          @cancel-task="emit('cancelBackgroundTask', $event)"
          @inspect-task="emit('inspectBackgroundTask', $event)"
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
            <button
              v-if="!activeTurnId && backgroundTaskCount > 0"
              type="button"
              data-testid="background-tray-toggle"
              :aria-expanded="showBackgroundTray"
              class="inline-flex min-w-0 items-center gap-1.5 text-left text-sm font-semibold text-highlighted hover:text-primary"
              @click="toggleBackgroundDrawer"
            >
              <span class="truncate">{{ stageText }}</span>
              <span class="shrink-0 font-mono text-[11px] text-muted">
                {{ showBackgroundTray ? '▾' : '▸' }}
              </span>
            </button>
            <span
              v-else
              class="truncate text-sm font-semibold text-highlighted"
            >
              {{ stageText }}
            </span>
            <span
              v-if="activeApproval?.background_task_title"
              data-testid="approval-task-title"
              class="rounded bg-primary/15 px-1.5 py-0.5 text-[10px] font-semibold text-primary ring-1 ring-primary/30"
            >
              {{ activeApproval.background_task_title }}
            </span>
            <span
              v-if="activeApproval?.tool_name"
              data-testid="approval-tool-name"
              class="rounded bg-warning/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-warning ring-1 ring-warning/40"
            >
              {{ activeApproval.tool_name }}
            </span>
            <span
              v-if="approvalQueueCount > 1"
              data-testid="approval-queue-count"
              class="rounded-full bg-elevated px-1.5 py-0.5 font-mono text-[10px] font-semibold text-muted ring-1 ring-default"
            >
              1 of {{ approvalQueueCount }}
            </span>
            <button
              v-if="activeTurnId && backgroundTaskCount > 0"
              type="button"
              data-testid="background-count-badge"
              :aria-expanded="showBackgroundTray"
              class="shrink-0 rounded-full bg-primary/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-primary ring-1 ring-primary/30 hover:bg-primary/25"
              @click="toggleBackgroundDrawer"
            >
              +{{ backgroundTaskCount }} bg
            </button>
            <span
              v-if="activeTurnId && elapsedLabel"
              class="shrink-0 rounded-full bg-primary/10 px-2 py-0.5 font-mono text-[11px] text-primary"
            >
              {{ elapsedLabel }}
            </span>
          </div>
          <p
            v-if="activeApproval"
            data-testid="approval-summary"
            class="m-0 mt-0.5 truncate text-xs text-warning"
          >
            {{ activeApproval.action_summary }}
          </p>
        </div>

        <div
          v-if="!hasApproval && (activeTurnId || retryAvailable || actionLabel)"
          class="flex shrink-0 items-center gap-1.5"
        >
          <button
            v-if="activeTurnId && canMoveToBackground"
            type="button"
            data-testid="move-to-background-btn"
            aria-label="Move to background"
            title="Move to background"
            class="inline-flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary/15 text-primary ring-1 ring-primary/30 hover:bg-primary/25"
            @click="emit('moveToBackground')"
          >
            <UIcon
              name="i-lucide-picture-in-picture-2"
              class="size-4"
            />
          </button>
          <button
            v-if="activeTurnId"
            type="button"
            aria-label="Stop"
            title="Stop"
            class="inline-flex size-8 shrink-0 items-center justify-center rounded-lg bg-elevated text-default hover:bg-accented"
            @click="emit('cancel')"
          >
            <UIcon
              name="i-lucide-square"
              class="size-3.5 fill-current"
            />
          </button>
          <button
            v-else-if="retryAvailable"
            type="button"
            data-testid="stage-retry-btn"
            class="shrink-0 rounded-lg bg-error/15 px-2.5 py-1 text-xs font-semibold text-error ring-1 ring-error/40 hover:bg-error/25"
            @click="emit('retry')"
          >
            Retry
          </button>
          <button
            v-else-if="actionLabel"
            type="button"
            data-testid="stage-action-btn"
            class="shrink-0 rounded-lg bg-warning/15 px-2.5 py-1 text-xs font-semibold text-warning ring-1 ring-warning/50 hover:bg-warning/25"
            @click="emit('action')"
          >
            {{ actionLabel }}
          </button>
        </div>
      </div>

      <ApprovalGateCard
        v-if="activeApproval"
        :approval="activeApproval"
        class="pb-1"
        @approve="emit('approve', $event)"
        @approve-site-task="emit('approveSiteTask', $event)"
        @approve-standing="emit('approveStanding', $event)"
        @approve-task="emit('approveTask', $event)"
        @reject="emit('reject', $event)"
        @handoff-action="(id, action) => emit('handoffAction', id, action)"
      />

      <BackgroundTaskTray
        v-if="showBackgroundTray"
        :tasks="activeBackgroundTasks"
        class="pb-1"
        @cancel-task="emit('cancelBackgroundTask', $event)"
        @inspect-task="emit('inspectBackgroundTask', $event)"
      />
    </div>
  </div>
</template>
