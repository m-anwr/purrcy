import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import type { ReminderCardItem, ReminderRecord } from '../app/types/generated/types.gen'
import { groupOpenReminders, isReminderDue, useReminders } from '../app/composables/useReminders'
import ReminderAlertBanner from '../app/components/ReminderAlertBanner.vue'
import RemindersDrawer from '../app/components/RemindersDrawer.vue'
import TimelineBubble from '../app/components/TimelineBubble.vue'

function makeReminder(overrides: Partial<ReminderRecord> = {}): ReminderRecord {
  return {
    id: 'rem_abc123456789',
    title: 'Call dentist',
    notes: '',
    status: 'open',
    remind_at: '2026-12-24T12:00:00+00:00',
    snoozed_until: null,
    effective_at: '2026-12-24T12:00:00+00:00',
    recurrence: null,
    priority: 'urgent',
    source: 'user',
    source_ref: null,
    last_fired_at: null,
    created_at: '2026-12-24T08:00:00+00:00',
    updated_at: '2026-12-24T08:00:00+00:00',
    completed_at: null,
    ...overrides,
  }
}

const uiStubs = {
  UIcon: { template: '<span />' },
  UAlert: {
    props: ['title', 'description', 'actions', 'close', 'color', 'variant', 'orientation', 'icon', 'ui'],
    emits: ['update:open'],
    template: `
      <div>
        <p v-if="title">{{ title }}</p>
        <p v-if="description">{{ description }}</p>
        <button
          v-for="(act, idx) in (actions || [])"
          :key="idx"
          type="button"
          :data-testid="act['data-testid']"
          @click="act.onClick && act.onClick()"
        >{{ act.label }}</button>
        <button
          v-if="close"
          type="button"
          :data-testid="typeof close === 'object' ? close['data-testid'] : undefined"
          @click="$emit('update:open', false)"
        >Close</button>
      </div>
    `,
  },
  UButton: {
    props: ['disabled', 'type'],
    template: '<button :type="type || \'button\'" :disabled="disabled"><slot /></button>',
  },
  USlideover: {
    props: ['open', 'title'],
    template: '<div v-if="open" data-testid="slideover"><slot name="body" /></div>',
  },
  Markdown: {
    props: ['value'],
    template: '<div>{{ value }}</div>',
  },
  AttachmentThumb: { template: '<div />' },
  AttachmentFileCard: { template: '<div />' },
}

describe('Reminders helpers & composable', () => {
  it('groups open reminders into overdue, today, upcoming, and undated', () => {
    const now = new Date('2026-12-24T14:00:00.000Z')
    const overdue = makeReminder({
      id: 'rem_overdue',
      title: 'Overdue item',
      remind_at: '2026-12-24T10:00:00.000Z',
      effective_at: '2026-12-24T10:00:00.000Z',
    })
    const today = makeReminder({
      id: 'rem_today',
      title: 'Later today',
      remind_at: '2026-12-24T18:00:00.000Z',
      effective_at: '2026-12-24T18:00:00.000Z',
    })
    const upcoming = makeReminder({
      id: 'rem_upcoming',
      title: 'Next week',
      remind_at: '2026-12-29T09:00:00.000Z',
      effective_at: '2026-12-29T09:00:00.000Z',
    })
    const undated = makeReminder({
      id: 'rem_undated',
      title: 'Undated open loop',
      remind_at: null,
      effective_at: null,
    })

    const grouped = groupOpenReminders([upcoming, undated, today, overdue], now)
    expect(grouped.overdue.map((r) => r.id)).toEqual(['rem_overdue'])
    expect(grouped.today.map((r) => r.id)).toEqual(['rem_today'])
    expect(grouped.upcoming.map((r) => r.id)).toEqual(['rem_upcoming'])
    expect(grouped.undated.map((r) => r.id)).toEqual(['rem_undated'])

    expect(isReminderDue(overdue, now.getTime())).toBe(true)
    expect(isReminderDue(today, now.getTime())).toBe(false)
    expect(isReminderDue(undated, now.getTime())).toBe(false)
  })

  it('tracks live reminder.fired, reminder.updated, and reminder.deleted events', () => {
    const fetchMock = vi.fn()
    const state = useReminders({ authorizedFetch: fetchMock })
    const dueItem = makeReminder({
      id: 'rem_fire1',
      remind_at: '2020-01-01T00:00:00+00:00',
      effective_at: '2020-01-01T00:00:00+00:00',
    })

    state.applyServerEvent({ type: 'reminder.fired', reminder: dueItem })
    expect(state.firingAlerts.value).toHaveLength(1)
    expect(state.dueCount.value).toBe(1)

    state.applyServerEvent({
      type: 'reminder.updated',
      reminder: { ...dueItem, status: 'done', completed_at: '2026-12-24T15:00:00+00:00' },
    })
    expect(state.firingAlerts.value).toHaveLength(0)
    expect(state.dueCount.value).toBe(0)
    expect(state.recentCompleted.value).toHaveLength(1)

    state.applyServerEvent({ type: 'reminder.deleted', reminder_id: 'rem_fire1' })
    expect(state.recentCompleted.value).toHaveLength(0)
  })
})

describe('ReminderAlertBanner', () => {
  it('syncs floating Nuxt UI toasts and emits done, snooze, discuss, and dismiss actions', async () => {
    const added: Array<Record<string, unknown>> = []
    const removed: Array<string | number> = []
    const fakeToast = {
      add(t: Record<string, unknown>) {
        added.push(t)
        return t
      },
      remove(id: string | number) {
        removed.push(id)
      },
    }

    const alert = makeReminder({ id: 'rem_banner1', title: 'Take meds' })
    const wrapper = mount(ReminderAlertBanner, {
      props: { alerts: [alert], toast: fakeToast as never },
      global: { stubs: uiStubs },
    })

    expect(added).toHaveLength(1)
    const toastObj = added[0]!
    expect(toastObj.title).toBe('Take meds')
    expect(toastObj.duration).toBe(0)
    expect(toastObj.progress).toBe(false)

    const actions = toastObj.actions as Array<{ label: string; onClick?: () => void }>
    actions.find(a => a.label === 'Done')?.onClick?.()
    actions.find(a => a.label === 'Snooze 15m')?.onClick?.()
    actions.find(a => a.label === 'Discuss')?.onClick?.()

    const onUpdateOpen = toastObj['onUpdate:open'] as ((open: boolean) => void) | undefined
    onUpdateOpen?.(false)

    expect(wrapper.emitted('done')?.[0]).toEqual(['rem_banner1'])
    expect(wrapper.emitted('snooze')?.[0]).toEqual(['rem_banner1', 15])
    expect(wrapper.emitted('discuss')?.[0]).toEqual([alert])
    expect(wrapper.emitted('dismiss')?.[0]).toEqual(['rem_banner1'])

    await wrapper.setProps({ alerts: [] })
    wrapper.unmount()
  })
})

describe('RemindersDrawer', () => {
  it('renders sections, hides empty ones, and supports completed reopen & quick create', async () => {
    const openItem = makeReminder({
      id: 'rem_1',
      title: 'Follow up with Sam',
      remind_at: null,
      effective_at: null,
    })
    const completedItem = makeReminder({
      id: 'rem_2',
      title: 'Old finished task',
      status: 'done',
      completed_at: '2026-12-24T10:00:00+00:00',
    })
    const wrapper = mount(RemindersDrawer, {
      props: {
        open: true,
        openReminders: [openItem],
        recentCompleted: [completedItem],
      },
      global: { stubs: uiStubs },
    })

    expect(wrapper.find('[data-testid="reminders-section-overdue"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="reminders-section-undated"]').exists()).toBe(true)

    await wrapper.get('[data-testid="reminders-completed-toggle"]').trigger('click')
    await wrapper.get('[data-testid="reminder-reopen-rem_2"]').trigger('click')
    expect(wrapper.emitted('reopen')?.[0]).toEqual(['rem_2'])

    await wrapper.get('[data-testid="reminders-add-toggle"]').trigger('click')
    await wrapper.get('[data-testid="reminders-add-title"]').setValue('Buy milk')
    await wrapper.get('[data-testid="reminders-add-form"]').trigger('submit')
    expect(wrapper.emitted('create')?.[0]?.[0]).toMatchObject({
      title: 'Buy milk',
      remind_at: null,
      source: 'user',
    })
  })
})

describe('TimelineBubble inline reminder cards', () => {
  it('renders one-tap offer card and confirmation card actions', async () => {
    const cards: ReminderCardItem[] = [
      {
        kind: 'confirmation',
        action: 'created',
        reminder_id: 'rem_created1',
        title: 'Call dentist',
        notes: '',
        remind_at: '2026-12-25T09:00:00+00:00',
        recurrence: null,
        priority: 'urgent',
      },
      {
        kind: 'offer',
        action: 'offer',
        reminder_id: null,
        title: 'Pack passport',
        notes: 'Before flight',
        remind_at: null,
        recurrence: null,
        priority: 'urgent',
      },
    ]

    const wrapper = mount(TimelineBubble, {
      props: {
        role: 'assistant',
        content: 'Done!',
        createdAt: '2026-12-24T12:00:00+00:00',
        reminderCards: cards,
      },
      global: { stubs: uiStubs },
    })

    await wrapper.get('[data-testid="reminder-confirm-undo"]').trigger('click')
    await wrapper.get('[data-testid="reminder-confirm-edit"]').trigger('click')
    await wrapper.get('[data-testid="reminder-offer-add"]').trigger('click')

    expect(wrapper.emitted('undoReminder')?.[0]).toEqual(['rem_created1'])
    expect(wrapper.emitted('editReminder')?.[0]).toEqual(['rem_created1'])
    expect(wrapper.emitted('acceptReminderOffer')?.[0]).toEqual([cards[1]])
    expect(wrapper.find('[data-testid="reminder-offer-added"]').exists()).toBe(true)
  })
})

describe('Alarm Reminder UI', () => {
  it('supports creating and displaying Alarm Reminders in RemindersDrawer and ReminderAlertBanner', async () => {
    const alarmItem = makeReminder({
      id: 'rem_alarm_ui',
      title: 'Wake up — Odai exam',
      alert_mode: 'alarm',
      escalate_every_minutes: 5,
      max_escalation_minutes: 60,
      escalation_count: 2,
    })

    const drawer = mount(RemindersDrawer, {
      props: {
        open: true,
        openReminders: [alarmItem],
        recentCompleted: [],
      },
      global: { stubs: uiStubs },
    })

    expect(drawer.find('[data-testid="reminder-alarm-badge-rem_alarm_ui"]').exists()).toBe(true)

    await drawer.get('[data-testid="reminders-add-toggle"]').trigger('click')
    await drawer.get('[data-testid="reminders-add-title"]').setValue('Morning wake-up')
    await drawer.get('[data-testid="reminders-add-time"]').setValue('2026-12-28T05:45')
    await drawer.get('[data-testid="reminders-add-alarm-toggle"]').setValue(true)
    await drawer.get('[data-testid="reminders-add-form"]').trigger('submit')

    const created = drawer.emitted('create')?.[0]?.[0] as Record<string, unknown> | undefined
    expect(created?.alert_mode).toBe('alarm')

    // ReminderAlertBanner uses error color and 5m snooze for Alarm Reminders
    const added: Array<{ color?: string, actions?: Array<{ label?: string }> }> = []
    mount(ReminderAlertBanner, {
      props: {
        alerts: [alarmItem],
        toast: {
          add: (t) => added.push(t),
          remove: () => {},
        },
      },
    })
    expect(added).toHaveLength(1)
    expect(added[0]?.color).toBe('error')
    expect(added[0]?.actions?.map((a) => a.label)).toContain('Snooze 5m')
    expect(added[0]?.actions?.map((a) => a.label)).not.toContain('Done')
  })
})
