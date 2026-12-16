<script setup lang="ts">
import type { PendingApprovalSnapshot } from '../types/generated/types.gen'

withDefaults(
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
  reject: [approvalId: string]
}>()
</script>

<template>
  <div
    data-testid="approval-gate-card"
    class="flex w-full flex-col gap-2"
  >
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
    <pre
      data-testid="approval-detail"
      class="m-0 max-h-32 overflow-auto whitespace-pre-wrap break-all rounded-lg border border-warning/40 bg-default/90 p-2 font-mono text-[11px] leading-relaxed text-default"
    >{{ approval.detail }}</pre>
    <div class="flex flex-wrap items-center justify-end gap-2">
      <button
        type="button"
        data-testid="approval-reject-btn"
        class="rounded-lg bg-elevated px-3 py-1.5 text-xs font-semibold text-default ring-1 ring-accented hover:bg-accented"
        @click="emit('reject', approval.approval_id)"
      >
        Reject
      </button>
      <button
        type="button"
        data-testid="approval-approve-btn"
        class="rounded-lg bg-primary px-3 py-1.5 text-xs font-semibold text-inverted ring-1 ring-primary/50 hover:opacity-90"
        @click="emit('approve', approval.approval_id)"
      >
        {{ approval.grant_scope_label ? 'Approve once' : 'Approve' }}
      </button>
      <button
        v-if="approval.grant_scope_label"
        type="button"
        data-testid="approval-approve-site-btn"
        class="rounded-lg bg-primary/15 px-3 py-1.5 text-xs font-semibold text-primary ring-1 ring-primary/40 hover:bg-primary/25"
        @click="emit('approveSiteTask', approval.approval_id)"
      >
        {{ approval.grant_scope_label }}
      </button>
    </div>
  </div>
</template>
