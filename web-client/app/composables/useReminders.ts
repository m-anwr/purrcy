import { computed, ref } from 'vue'
import type {
  ReminderCompleteRequest,
  ReminderCreateRequest,
  ReminderDeletedEvent,
  ReminderFiredEvent,
  ReminderListResponse,
  ReminderRecord,
  ReminderSnoozeRequest,
  ReminderUpdateRequest,
  ReminderUpdatedEvent,
} from '../types/generated/types.gen'

export type RemindersAuthorizedFetch = (path: string, init?: RequestInit) => Promise<Response>

export interface UseRemindersOptions {
  authorizedFetch: RemindersAuthorizedFetch
  enabled?: () => boolean
}

export function isReminderDue(reminder: ReminderRecord, nowMs = Date.now()): boolean {
  if (reminder.status !== 'open') return false
  const effective = reminder.effective_at ?? reminder.snoozed_until ?? reminder.remind_at
  if (!effective) return false
  const parsed = Date.parse(effective)
  return !Number.isNaN(parsed) && parsed <= nowMs
}

export function groupOpenReminders(reminders: readonly ReminderRecord[], now = new Date()) {
  const nowMs = now.getTime()
  const endOfToday = new Date(now)
  endOfToday.setHours(23, 59, 59, 999)
  const endOfTodayMs = endOfToday.getTime()

  const overdue: ReminderRecord[] = []
  const today: ReminderRecord[] = []
  const upcoming: ReminderRecord[] = []
  const undated: ReminderRecord[] = []

  for (const item of reminders) {
    if (item.status !== 'open') continue
    const effective = item.effective_at ?? item.snoozed_until ?? item.remind_at
    if (!effective) {
      undated.push(item)
      continue
    }
    const ts = Date.parse(effective)
    if (Number.isNaN(ts)) {
      undated.push(item)
    } else if (ts <= nowMs) {
      overdue.push(item)
    } else if (ts <= endOfTodayMs) {
      today.push(item)
    } else {
      upcoming.push(item)
    }
  }

  const byEffectiveAsc = (a: ReminderRecord, b: ReminderRecord) => {
    const ta = Date.parse(a.effective_at ?? a.snoozed_until ?? a.remind_at ?? '') || 0
    const tb = Date.parse(b.effective_at ?? b.snoozed_until ?? b.remind_at ?? '') || 0
    return ta - tb
  }
  const byCreatedDesc = (a: ReminderRecord, b: ReminderRecord) =>
    (Date.parse(b.created_at) || 0) - (Date.parse(a.created_at) || 0)

  overdue.sort(byEffectiveAsc)
  today.sort(byEffectiveAsc)
  upcoming.sort(byEffectiveAsc)
  undated.sort(byCreatedDesc)

  return { overdue, today, upcoming, undated }
}

export function useReminders(options: UseRemindersOptions) {
  const openReminders = ref<ReminderRecord[]>([])
  const recentCompleted = ref<ReminderRecord[]>([])
  const firingAlerts = ref<ReminderRecord[]>([])
  const loading = ref(false)
  const error = ref<string | null>(null)
  const nowTick = ref(Date.now())

  const dueCount = computed(() => {
    const ts = nowTick.value
    return openReminders.value.filter((item) => isReminderDue(item, ts)).length
  })

  function bumpClock(): void {
    nowTick.value = Date.now()
  }

  function upsertLocal(record: ReminderRecord): void {
    openReminders.value = openReminders.value.filter((item) => item.id !== record.id)
    recentCompleted.value = recentCompleted.value.filter((item) => item.id !== record.id)
    if (record.status === 'open') {
      openReminders.value = [record, ...openReminders.value]
      if (!isReminderDue(record, Date.now())) {
        firingAlerts.value = firingAlerts.value.filter((item) => item.id !== record.id)
      }
    } else {
      recentCompleted.value = [record, ...recentCompleted.value].slice(0, 20)
      firingAlerts.value = firingAlerts.value.filter((item) => item.id !== record.id)
    }
    bumpClock()
  }

  function removeLocal(reminderId: string): void {
    openReminders.value = openReminders.value.filter((item) => item.id !== reminderId)
    recentCompleted.value = recentCompleted.value.filter((item) => item.id !== reminderId)
    firingAlerts.value = firingAlerts.value.filter((item) => item.id !== reminderId)
    bumpClock()
  }

  function applyDueSnapshot(due: ReminderRecord[]): void {
    for (const item of due) {
      if (!openReminders.value.some((existing) => existing.id === item.id)) {
        openReminders.value = [item, ...openReminders.value]
      }
    }
    bumpClock()
  }

  function applyServerEvent(
    event: ReminderUpdatedEvent | ReminderDeletedEvent | ReminderFiredEvent,
  ): void {
    if (event.type === 'reminder.deleted') {
      removeLocal(event.reminder_id)
      return
    }
    if (event.type === 'reminder.updated') {
      upsertLocal(event.reminder)
      return
    }
    if (event.type === 'reminder.fired') {
      upsertLocal(event.reminder)
      const exists = firingAlerts.value.some((item) => item.id === event.reminder.id)
      if (!exists) {
        firingAlerts.value = [event.reminder, ...firingAlerts.value]
      } else {
        firingAlerts.value = firingAlerts.value.map((item) =>
          item.id === event.reminder.id ? event.reminder : item,
        )
      }
    }
  }

  function dismissAlert(reminderId: string): void {
    firingAlerts.value = firingAlerts.value.filter((item) => item.id !== reminderId)
  }

  async function refresh(): Promise<void> {
    if (options.enabled && !options.enabled()) return
    loading.value = true
    error.value = null
    try {
      const resp = await options.authorizedFetch('/api/reminders')
      if (!resp.ok) {
        error.value = `Could not load reminders (${resp.status}).`
        return
      }
      const data = (await resp.json()) as ReminderListResponse
      openReminders.value = data.open ?? []
      recentCompleted.value = data.recent_completed ?? []
      bumpClock()
    } catch {
      error.value = 'Could not reach Host Node.'
    } finally {
      loading.value = false
    }
  }

  async function createReminder(payload: ReminderCreateRequest): Promise<ReminderRecord | null> {
    error.value = null
    const resp = await options.authorizedFetch('/api/reminders', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    if (!resp.ok) {
      error.value = `Could not create reminder (${resp.status}).`
      return null
    }
    const created = (await resp.json()) as ReminderRecord
    upsertLocal(created)
    return created
  }

  async function updateReminder(
    reminderId: string,
    payload: ReminderUpdateRequest,
  ): Promise<ReminderRecord | null> {
    error.value = null
    const resp = await options.authorizedFetch(`/api/reminders/${encodeURIComponent(reminderId)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    if (!resp.ok) {
      error.value = `Could not update reminder (${resp.status}).`
      return null
    }
    const updated = (await resp.json()) as ReminderRecord
    upsertLocal(updated)
    return updated
  }

  async function completeReminder(
    reminderId: string,
    status: ReminderCompleteRequest['status'] = 'done',
  ): Promise<ReminderRecord | null> {
    error.value = null
    const resp = await options.authorizedFetch(
      `/api/reminders/${encodeURIComponent(reminderId)}/complete`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ status }),
      },
    )
    if (!resp.ok) {
      error.value = `Could not complete reminder (${resp.status}).`
      return null
    }
    const updated = (await resp.json()) as ReminderRecord
    upsertLocal(updated)
    return updated
  }

  async function snoozeReminder(
    reminderId: string,
    payload: ReminderSnoozeRequest = { minutes: 15 },
  ): Promise<ReminderRecord | null> {
    error.value = null
    const resp = await options.authorizedFetch(
      `/api/reminders/${encodeURIComponent(reminderId)}/snooze`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    )
    if (!resp.ok) {
      error.value = `Could not snooze reminder (${resp.status}).`
      return null
    }
    const updated = (await resp.json()) as ReminderRecord
    upsertLocal(updated)
    return updated
  }

  async function reopenReminder(reminderId: string): Promise<ReminderRecord | null> {
    error.value = null
    const resp = await options.authorizedFetch(
      `/api/reminders/${encodeURIComponent(reminderId)}/reopen`,
      { method: 'POST' },
    )
    if (!resp.ok) {
      error.value = `Could not reopen reminder (${resp.status}).`
      return null
    }
    const updated = (await resp.json()) as ReminderRecord
    upsertLocal(updated)
    return updated
  }

  async function deleteReminder(reminderId: string): Promise<boolean> {
    error.value = null
    const resp = await options.authorizedFetch(`/api/reminders/${encodeURIComponent(reminderId)}`, {
      method: 'DELETE',
    })
    if (!resp.ok) {
      error.value = `Could not delete reminder (${resp.status}).`
      return false
    }
    removeLocal(reminderId)
    return true
  }

  function reset(): void {
    openReminders.value = []
    recentCompleted.value = []
    firingAlerts.value = []
    error.value = null
  }

  return {
    openReminders,
    recentCompleted,
    firingAlerts,
    loading,
    error,
    dueCount,
    bumpClock,
    refresh,
    applyDueSnapshot,
    applyServerEvent,
    dismissAlert,
    createReminder,
    updateReminder,
    completeReminder,
    snoozeReminder,
    reopenReminder,
    deleteReminder,
    reset,
  }
}
