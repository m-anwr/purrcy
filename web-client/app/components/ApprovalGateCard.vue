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
  reject: [approvalId: string]
}>()
</script>

<template>
  <div
    data-testid="approval-gate-card"
    class="flex w-full flex-col gap-2"
  >
    <p
      v-if="showSummary"
      data-testid="approval-summary"
      class="m-0 text-xs text-warning"
    >
      {{ approval.action_summary }}
    </p>
    <pre
      data-testid="approval-detail"
      class="m-0 max-h-32 overflow-auto whitespace-pre-wrap break-all rounded-lg border border-warning/40 bg-default/90 p-2 font-mono text-[11px] leading-relaxed text-default"
    >{{ approval.detail }}</pre>
    <div class="flex items-center justify-end gap-2">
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
        Approve
      </button>
    </div>
  </div>
</template>
