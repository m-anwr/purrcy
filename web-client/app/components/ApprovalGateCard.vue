<script setup lang="ts">
import { computed } from 'vue'
import type { PendingApprovalSnapshot } from '../types/generated/types.gen'
import {
  useTurnActions,
  type ApprovalDecisionKind,
  type BrowserHandoffActionKind,
} from '../composables/useTurnActions'
import {
  formatAndroidCapability,
  MEMORY_CONTEXT_LABEL,
  parseRoutineApprovalAccess,
} from '../utils/routineAccess'

const props = withDefaults(
  defineProps<{
    approval: PendingApprovalSnapshot
    showSummary?: boolean
  }>(),
  {
    showSummary: false,
  },
)

const emit = defineEmits<{
  approve: [approvalId: string]
  approveSiteTask: [approvalId: string]
  approveStanding: [approvalId: string]
  approveTask: [approvalId: string]
  reject: [approvalId: string]
  handoffAction: [approvalId: string, action: 'open_workstation' | 'resume' | 'cancel']
}>()

const turnActions = useTurnActions()

function onDecision(decision: ApprovalDecisionKind): void {
  const id = props.approval.approval_id
  if (turnActions) {
    turnActions.decideApproval(id, decision)
    return
  }
  if (decision === 'approve') emit('approve', id)
  else if (decision === 'approve_site_task') emit('approveSiteTask', id)
  else if (decision === 'approve_standing') emit('approveStanding', id)
  else if (decision === 'approve_task') emit('approveTask', id)
  else emit('reject', id)
}

function onHandoff(action: BrowserHandoffActionKind): void {
  const id = props.approval.approval_id
  if (turnActions) {
    turnActions.handoffAction(id, action)
    return
  }
  emit('handoffAction', id, action)
}

const isBrowserHandoff = computed(() => props.approval.kind === 'browser_handoff')
const isHandedOff = computed(
  () => isBrowserHandoff.value && props.approval.handoff_state === 'handed_off',
)
const routineAccess = computed(() =>
  parseRoutineApprovalAccess(props.approval.tool_name, props.approval.detail),
)
</script>

<template>
  <div
    data-testid="approval-gate-card"
    class="flex w-full flex-col gap-2"
  >
    <template v-if="isBrowserHandoff">
      <template v-if="isHandedOff">
        <p
          data-testid="handoff-waiting-status"
          class="m-0 text-xs font-medium text-warning"
        >
          Waiting in workstation browser…
        </p>
        <p
          data-testid="handoff-reason"
          class="m-0 text-xs text-muted"
        >
          {{ approval.action_summary }}
        </p>
        <div class="flex items-center justify-end gap-2">
          <button
            type="button"
            data-testid="handoff-cancel-btn"
            class="rounded-lg bg-elevated px-3 py-1.5 text-xs font-semibold text-default ring-1 ring-accented hover:bg-accented"
            @click="onHandoff('cancel')"
          >
            Cancel
          </button>
          <button
            type="button"
            data-testid="handoff-resume-btn"
            class="rounded-lg bg-primary px-3 py-1.5 text-xs font-semibold text-inverted ring-1 ring-primary/50 hover:opacity-90"
            @click="onHandoff('resume')"
          >
            Resume
          </button>
        </div>
      </template>

      <template v-else>
        <p
          data-testid="handoff-reason"
          class="m-0 text-xs font-medium text-warning"
        >
          {{ approval.action_summary }}
        </p>
        <pre
          data-testid="handoff-url"
          class="m-0 max-h-20 overflow-auto whitespace-pre-wrap break-all rounded-lg border border-warning/40 bg-default/90 p-2 font-mono text-[11px] leading-relaxed text-default"
        >{{ approval.detail }}</pre>
        <p
          data-testid="handoff-remote-hint"
          class="m-0 text-[11px] text-muted"
        >
          Opens on your workstation — or move to background / cancel
        </p>
        <div
          v-if="approval.handoff_error"
          data-testid="handoff-error-banner"
          role="alert"
          class="rounded-lg border border-error/40 bg-error/10 px-2.5 py-1.5 text-xs text-error"
        >
          {{ approval.handoff_error }}
        </div>
        <div class="flex items-center justify-end gap-2">
          <button
            type="button"
            data-testid="handoff-cancel-btn"
            class="rounded-lg bg-elevated px-3 py-1.5 text-xs font-semibold text-default ring-1 ring-accented hover:bg-accented"
            @click="onHandoff('cancel')"
          >
            Cancel
          </button>
          <button
            type="button"
            data-testid="handoff-open-btn"
            class="rounded-lg bg-primary px-3 py-1.5 text-xs font-semibold text-inverted ring-1 ring-primary/50 hover:opacity-90"
            @click="onHandoff('open_workstation')"
          >
            Open on workstation
          </button>
        </div>
      </template>
    </template>

    <template v-else>
      <div
        v-if="showSummary || approval.risk_badge"
        class="flex flex-wrap items-center gap-1.5"
      >
        <span
          v-if="approval.risk_badge"
          data-testid="approval-risk-badge"
          class="rounded-full bg-error/15 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-error ring-1 ring-error/40"
        >
          {{ approval.risk_badge }}
        </span>
        <p
          v-if="showSummary"
          data-testid="approval-summary"
          class="m-0 text-xs text-warning"
        >
          {{ approval.action_summary }}
        </p>
      </div>
      <div
        v-if="routineAccess"
        data-testid="routine-approval-access"
        class="flex flex-col gap-1.5 rounded-lg border border-warning/30 bg-elevated/60 px-2.5 py-2 text-[11px] text-muted"
      >
        <div
          v-if="routineAccess.allowedAndroidCapabilities.length"
          data-testid="routine-approval-android-capabilities"
          class="flex flex-wrap items-center gap-1"
        >
          <span class="font-medium text-default">Android access:</span>
          <span
            v-for="capability in routineAccess.allowedAndroidCapabilities"
            :key="capability"
            class="rounded-full bg-default px-2 py-0.5 text-[10px] font-medium text-default ring-1 ring-accented"
          >
            {{ formatAndroidCapability(capability) }}
          </span>
        </div>
        <div
          v-if="routineAccess.allowMemoryContext"
          data-testid="routine-approval-memory-context"
          class="flex flex-wrap items-center gap-1"
        >
          <span class="font-medium text-default">Context:</span>
          <span class="rounded-full bg-primary/15 px-2 py-0.5 text-[10px] font-medium text-primary ring-1 ring-primary/30">
            {{ MEMORY_CONTEXT_LABEL }}
          </span>
        </div>
        <p
          v-if="routineAccess.deviceId"
          data-testid="routine-approval-pinned-device"
          class="m-0"
        >
          <span class="font-medium text-default">Pinned device:</span>
          <span class="ml-1 font-mono text-default">{{ routineAccess.deviceId }}</span>
        </p>
      </div>
      <pre
        data-testid="approval-detail"
        class="m-0 max-h-32 overflow-auto whitespace-pre-wrap break-all rounded-lg border border-warning/40 bg-default/90 p-2 font-mono text-[11px] leading-relaxed text-default"
      >{{ approval.detail }}</pre>
      <div class="flex flex-wrap items-center justify-end gap-2">
        <button
          type="button"
          data-testid="approval-reject-btn"
          class="rounded-lg bg-elevated px-3 py-1.5 text-xs font-semibold text-default ring-1 ring-accented hover:bg-accented"
          @click="onDecision('reject')"
        >
          Reject
        </button>
        <button
          type="button"
          data-testid="approval-approve-btn"
          class="rounded-lg bg-primary px-3 py-1.5 text-xs font-semibold text-inverted ring-1 ring-primary/50 hover:opacity-90"
          @click="onDecision('approve')"
        >
          {{ approval.grant_scope_label ? 'Approve once' : 'Approve' }}
        </button>
        <button
          v-if="approval.grant_scope_label"
          type="button"
          data-testid="approval-approve-site-btn"
          class="rounded-lg bg-primary/15 px-3 py-1.5 text-xs font-semibold text-primary ring-1 ring-primary/40 hover:bg-primary/25"
          @click="onDecision('approve_site_task')"
        >
          {{ approval.grant_scope_label }}
        </button>
        <button
          v-if="approval.task_grant_label"
          type="button"
          data-testid="approval-approve-task-btn"
          class="rounded-lg bg-primary/15 px-3 py-1.5 text-xs font-semibold text-primary ring-1 ring-primary/40 hover:bg-primary/25"
          @click="onDecision('approve_task')"
        >
          {{ approval.task_grant_label }}
        </button>
        <button
          v-if="approval.standing_grant_label"
          type="button"
          data-testid="approval-approve-standing-btn"
          class="rounded-lg bg-primary/15 px-3 py-1.5 text-xs font-semibold text-primary ring-1 ring-primary/40 hover:bg-primary/25"
          @click="onDecision('approve_standing')"
        >
          {{ approval.standing_grant_label }}
        </button>
      </div>
    </template>
  </div>
</template>
