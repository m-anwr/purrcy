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
      class="m-0 text-xs text-amber-100/90"
    >
      {{ approval.action_summary }}
    </p>
    <pre
      data-testid="approval-detail"
      class="m-0 max-h-32 overflow-auto whitespace-pre-wrap break-all rounded-lg border border-amber-500/30 bg-slate-950/80 p-2 font-mono text-[11px] leading-relaxed text-slate-200"
    >{{ approval.detail }}</pre>
    <div class="flex items-center justify-end gap-2">
      <button
        type="button"
        data-testid="approval-reject-btn"
        class="rounded-lg bg-slate-800/90 px-3 py-1.5 text-xs font-semibold text-slate-200 ring-1 ring-slate-600/70 hover:bg-slate-700"
        @click="emit('reject', approval.approval_id)"
      >
        Reject
      </button>
      <button
        type="button"
        data-testid="approval-approve-btn"
        class="rounded-lg bg-emerald-500/25 px-3 py-1.5 text-xs font-semibold text-emerald-100 ring-1 ring-emerald-400/50 hover:bg-emerald-500/35"
        @click="emit('approve', approval.approval_id)"
      >
        Approve
      </button>
    </div>
  </div>
</template>
