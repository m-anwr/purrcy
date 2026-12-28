<script setup lang="ts">
import { onBeforeUnmount, watch } from 'vue'
import type { ButtonProps } from '@nuxt/ui'
import type { ReminderRecord } from '../types/generated/types.gen'

export interface ReminderToastAction extends ButtonProps {
  onClick?: (event?: MouseEvent) => void
}

export interface ReminderToastOptions {
  id: string
  title: string
  description?: string
  icon?: string
  color?: 'error' | 'primary' | 'secondary' | 'success' | 'info' | 'warning' | 'neutral'
  duration?: number
  progress?: boolean
  close?: boolean | Record<string, unknown>
  actions?: ReminderToastAction[]
  'onUpdate:open'?: (open: boolean) => void
}

export interface ReminderToastController {
  add: (toast: ReminderToastOptions) => unknown
  remove: (id: string | number) => void
}

const props = defineProps<{
  alerts: ReminderRecord[]
  /** Optional injection seam for unit tests; defaults to Nuxt UI's auto-imported `useToast()`. */
  toast?: ReminderToastController
}>()

const emit = defineEmits<{
  done: [reminderId: string]
  snooze: [reminderId: string, minutes: number]
  discuss: [reminder: ReminderRecord]
  dismiss: [reminderId: string]
}>()

const toast: ReminderToastController = props.toast ?? (useToast() as unknown as ReminderToastController)
const activeToastIds = new Set<string>()

function toastIdFor(reminderId: string): string {
  return `reminder:${reminderId}`
}

function formatTime(iso: string | null | undefined): string {
  if (!iso) return ''
  const dt = new Date(iso)
  if (Number.isNaN(dt.getTime())) return ''
  return dt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

function formatDescription(item: ReminderRecord): string | undefined {
  const parts = [formatTime(item.effective_at), item.notes?.trim() || ''].filter(Boolean)
  return parts.length > 0 ? parts.join(' · ') : undefined
}

function buildToast(item: ReminderRecord): ReminderToastOptions {
  const id = toastIdFor(item.id)
  const isAlarm = item.alert_mode === 'alarm'
  const snoozeMinutes = isAlarm ? 5 : 15
  const actions: ReminderToastAction[] = []
  if (!isAlarm) {
    actions.push({
      label: 'Done',
      icon: 'i-lucide-check',
      color: 'primary',
      variant: 'solid',
      size: 'xs',
      onClick: (e?: MouseEvent) => {
        e?.stopPropagation()
        emit('done', item.id)
      },
    })
  }
  actions.push(
    {
      label: `Snooze ${snoozeMinutes}m`,
      icon: 'i-lucide-clock',
      color: 'neutral',
      variant: 'subtle',
      size: 'xs',
      onClick: (e?: MouseEvent) => {
        e?.stopPropagation()
        emit('snooze', item.id, snoozeMinutes)
      },
    },
    {
      label: 'Discuss',
      icon: 'i-lucide-message-circle',
      color: 'neutral',
      variant: 'ghost',
      size: 'xs',
      onClick: (e?: MouseEvent) => {
        e?.stopPropagation()
        emit('discuss', item)
      },
    },
  )
  return {
    id,
    title: item.title,
    description: formatDescription(item),
    icon: isAlarm ? 'i-lucide-alarm-clock' : 'i-lucide-bell-ring',
    color: isAlarm ? 'error' : 'warning',
    duration: 0,
    progress: false,
    close: isAlarm
      ? false
      : {
          color: 'neutral',
          variant: 'ghost',
          'aria-label': 'Dismiss alert',
        },
    actions,
    'onUpdate:open': (open: boolean) => {
      if (!open && activeToastIds.has(id)) {
        activeToastIds.delete(id)
        emit('dismiss', item.id)
      }
    },
  }
}

watch(
  () => props.alerts,
  (nextAlerts) => {
    const nextIds = new Set(nextAlerts.map(item => toastIdFor(item.id)))

    // Remove toasts for alerts that are no longer active
    for (const id of [...activeToastIds]) {
      if (!nextIds.has(id)) {
        activeToastIds.delete(id)
        toast.remove(id)
      }
    }

    // Show floating toasts for newly firing alerts
    for (const item of nextAlerts) {
      const id = toastIdFor(item.id)
      if (!activeToastIds.has(id)) {
        activeToastIds.add(id)
        toast.add(buildToast(item))
      }
    }
  },
  { immediate: true, deep: true },
)

onBeforeUnmount(() => {
  for (const id of [...activeToastIds]) {
    activeToastIds.delete(id)
    toast.remove(id)
  }
})
</script>

<template>
  <!-- Floating reminder alerts are rendered by Nuxt UI's UApp toaster via useToast() -->
  <span
    v-if="false"
    data-testid="reminder-alert-banner"
  />
</template>
