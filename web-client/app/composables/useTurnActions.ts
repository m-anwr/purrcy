import { computed, inject, provide, ref, watch, type ComputedRef, type InjectionKey } from 'vue'
import type {
  BackgroundTaskSnapshot,
  PendingApprovalSnapshot,
} from '../types/generated/types.gen'

export type ApprovalDecisionKind =
  | 'approve'
  | 'approve_site_task'
  | 'approve_standing'
  | 'approve_task'
  | 'reject'

export type BrowserHandoffActionKind = 'open_workstation' | 'resume' | 'cancel'

export interface TurnActions {
  decideApproval: (approvalId: string, decision: ApprovalDecisionKind) => void
  handoffAction: (approvalId: string, action: BrowserHandoffActionKind) => void
}

export const TURN_ACTIONS_KEY: InjectionKey<TurnActions> = Symbol('purrcy.turnActions')

export function provideTurnActions(actions: TurnActions): void {
  provide(TURN_ACTIONS_KEY, actions)
}

export function useTurnActions(): TurnActions | null {
  return inject(TURN_ACTIONS_KEY, null)
}

/**
 * Shared Approval Gate queue & Background Task tray state used by both
 * CompanionView (Companion Mode) and FloatingStatusStage (Chat Mode).
 */
export function useApprovalAndBackgroundTray(
  getPendingApprovals: () => PendingApprovalSnapshot[],
  getActiveBackgroundTasks: () => BackgroundTaskSnapshot[],
) {
  const backgroundDrawerOpen = ref(false)

  const approvalQueue: ComputedRef<PendingApprovalSnapshot[]> = computed(() => getPendingApprovals())
  const activeApproval: ComputedRef<PendingApprovalSnapshot | null> = computed(
    () => approvalQueue.value[0] ?? null,
  )
  const approvalQueueCount = computed(() => approvalQueue.value.length)
  const hasApproval = computed(() => activeApproval.value !== null)

  const backgroundTaskCount = computed(() => getActiveBackgroundTasks().length)
  const showBackgroundTray = computed(
    () => backgroundDrawerOpen.value && backgroundTaskCount.value > 0,
  )

  watch(backgroundTaskCount, (count) => {
    if (count === 0) {
      backgroundDrawerOpen.value = false
    }
  })

  function toggleBackgroundTray(): void {
    if (backgroundTaskCount.value === 0) {
      backgroundDrawerOpen.value = false
      return
    }
    backgroundDrawerOpen.value = !backgroundDrawerOpen.value
  }

  return {
    backgroundDrawerOpen,
    approvalQueue,
    activeApproval,
    approvalQueueCount,
    hasApproval,
    backgroundTaskCount,
    showBackgroundTray,
    toggleBackgroundTray,
  }
}
