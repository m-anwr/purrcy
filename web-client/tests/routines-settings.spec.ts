import { mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import RoutinesSettings from '../app/components/RoutinesSettings.vue'
import type { RoutineSnapshot } from '../app/types/generated/types.gen'

it('shows the result of a check and lets the user pause and run the Routine', async () => {
  const routine: RoutineSnapshot = {
    id: 'routine_1',
    name: 'Calendar conflicts',
    brief: 'Check events.ics for conflicts.',
    timezone: 'America/New_York',
    enabled: true,
    next_run_at: '2026-03-08T14:00:00Z',
    last_run_at: '2026-03-07T15:00:00Z',
    last_outcome: 'nothing',
    last_error: null,
  }
  const authorizedFetch = vi.fn(async (_host: string, path: string, init?: RequestInit) => {
    if (init?.method === 'PATCH') {
      expect(path).toBe('/api/routines/routine_1')
      expect(init.body).toBe('{"enabled":false}')
      return new Response(JSON.stringify({ ...routine, enabled: false, next_run_at: null }))
    }
    if (init?.method === 'POST') {
      expect(path).toBe('/api/routines/routine_1/run')
      return new Response(JSON.stringify({ detail: 'Background Tasks are busy.' }), { status: 409 })
    }
    expect(path).toBe('/api/routines')
    return new Response(JSON.stringify([routine]))
  })
  const wrapper = mount(RoutinesSettings, {
    props: { activeHostUrl: 'http://localhost:8787', authorizedFetch },
    global: {
      stubs: {
        UButton: { template: '<button><slot /></button>' },
        UBadge: true,
        UCard: { template: '<div><slot name="header" /><slot /><slot name="footer" /></div>' },
        UAlert: { props: ['description'], template: '<div role="alert">{{ description }}</div>' },
        UEmpty: { props: ['title', 'description'], template: '<div>{{ title }} {{ description }}</div>' },
      },
    },
  })
  await vi.waitFor(() => expect(wrapper.text()).toContain('Nothing to report'))
  expect(wrapper.text()).toContain('America/New_York')
  await wrapper.get('[aria-label="Pause Calendar conflicts"]').trigger('click')
  await vi.waitFor(() => expect(wrapper.find('[aria-label="Resume Calendar conflicts"]').exists()).toBe(true))
  expect(wrapper.text()).not.toContain('Next run:')
  await wrapper.get('[aria-label="Run now: Calendar conflicts"]').trigger('click')
  await vi.waitFor(() => expect(wrapper.get('[role="alert"]').text()).toBe('Background Tasks are busy.'))
})

it('shows Alarm Reminders permission badge when allow_alarm_reminders is enabled', async () => {
  const routine: RoutineSnapshot = {
    id: 'routine_alarm',
    name: 'Wake escalation',
    brief: 'Check wake-up.',
    timezone: 'Africa/Cairo',
    enabled: true,
    allow_reminders: true,
    allow_alarm_reminders: true,
    next_run_at: '2026-12-28T03:45:00Z',
    last_run_at: null,
    last_outcome: null,
    last_error: null,
  }
  const authorizedFetch = vi.fn(async () => new Response(JSON.stringify([routine])))
  const wrapper = mount(RoutinesSettings, {
    props: { activeHostUrl: 'http://localhost:8787', authorizedFetch },
    global: {
      stubs: {
        UButton: { template: '<button><slot /></button>' },
        UBadge: { template: '<span><slot /></span>' },
        UCard: { template: '<div><slot name="header" /><slot /><slot name="footer" /></div>' },
        UAlert: { props: ['description'], template: '<div role="alert">{{ description }}</div>' },
        UEmpty: { props: ['title', 'description'], template: '<div>{{ title }} {{ description }}</div>' },
      },
    },
  })
  await vi.waitFor(() => expect(wrapper.text()).toContain('Wake escalation'))
  expect(wrapper.text()).toContain('Alarm Reminders')
})

it('shows Emergency Ring permission badge when allow_emergency_ring is enabled', async () => {
  const routine: RoutineSnapshot = {
    id: 'routine_emergency',
    name: 'VIP Emergency',
    brief: 'Ring on urgent VIP message.',
    timezone: 'Africa/Cairo',
    enabled: true,
    allow_emergency_ring: true,
    next_run_at: null,
    last_run_at: null,
    last_outcome: null,
    last_error: null,
  }
  const authorizedFetch = vi.fn(async () => new Response(JSON.stringify([routine])))
  const wrapper = mount(RoutinesSettings, {
    props: { activeHostUrl: 'http://localhost:8787', authorizedFetch },
    global: {
      stubs: {
        UButton: { template: '<button><slot /></button>' },
        UBadge: { template: '<span><slot /></span>' },
        UCard: { template: '<div><slot name="header" /><slot /><slot name="footer" /></div>' },
        UAlert: { props: ['description'], template: '<div role="alert">{{ description }}</div>' },
        UEmpty: { props: ['title', 'description'], template: '<div>{{ title }} {{ description }}</div>' },
      },
    },
  })
  await vi.waitFor(() => expect(wrapper.text()).toContain('VIP Emergency'))
  expect(wrapper.text()).toContain('Emergency Ring')
})

it('shows Android capabilities, personal context, and pinned device when configured', async () => {
  const routine: RoutineSnapshot = {
    id: 'routine_proactive',
    name: 'Hourly proactivity sweep',
    brief: 'Check notifications, calendar, SMS, and recent context.',
    timezone: 'Africa/Cairo',
    enabled: true,
    allowed_android_capabilities: [
      'notifications',
      'device_status',
      'location',
      'calendar',
      'contacts',
      'sms',
      'call_log',
    ],
    allow_memory_context: true,
    device_id: 'dev_pixel9',
    next_run_at: '2026-12-29T15:00:00Z',
    last_run_at: null,
    last_outcome: null,
    last_error: null,
  }
  const authorizedFetch = vi.fn(async () => new Response(JSON.stringify([routine])))
  const wrapper = mount(RoutinesSettings, {
    props: { activeHostUrl: 'http://localhost:8787', authorizedFetch },
    global: {
      stubs: {
        UButton: { template: '<button><slot /></button>' },
        UBadge: { template: '<span><slot /></span>' },
        UCard: { template: '<div><slot name="header" /><slot /><slot name="footer" /></div>' },
        UAlert: { props: ['description'], template: '<div role="alert">{{ description }}</div>' },
        UEmpty: { props: ['title', 'description'], template: '<div>{{ title }} {{ description }}</div>' },
      },
    },
  })
  await vi.waitFor(() => expect(wrapper.text()).toContain('Hourly proactivity sweep'))

  const androidSection = wrapper.get('[data-testid="routine-android-capabilities"]')
  for (const label of ['Notifications', 'Device status', 'Location', 'Calendar', 'Contacts', 'SMS', 'Call log']) {
    expect(androidSection.text()).toContain(label)
  }

  expect(wrapper.get('[data-testid="routine-memory-context"]').text()).toContain(
    'Memory & recent Timeline context',
  )
  expect(wrapper.get('[data-testid="routine-pinned-device"]').text()).toContain('dev_pixel9')
})

it('omits Android access, personal context, and pinned device when empty or default', async () => {
  const routine: RoutineSnapshot = {
    id: 'routine_minimal',
    name: 'Minimal check',
    brief: 'Check local scratch file.',
    timezone: 'UTC',
    enabled: true,
    allowed_android_capabilities: [],
    allow_memory_context: false,
    device_id: null,
    next_run_at: '2026-12-29T15:00:00Z',
    last_run_at: null,
    last_outcome: null,
    last_error: null,
  }
  const authorizedFetch = vi.fn(async () => new Response(JSON.stringify([routine])))
  const wrapper = mount(RoutinesSettings, {
    props: { activeHostUrl: 'http://localhost:8787', authorizedFetch },
    global: {
      stubs: {
        UButton: { template: '<button><slot /></button>' },
        UBadge: { template: '<span><slot /></span>' },
        UCard: { template: '<div><slot name="header" /><slot /><slot name="footer" /></div>' },
        UAlert: { props: ['description'], template: '<div role="alert">{{ description }}</div>' },
        UEmpty: { props: ['title', 'description'], template: '<div>{{ title }} {{ description }}</div>' },
      },
    },
  })
  await vi.waitFor(() => expect(wrapper.text()).toContain('Minimal check'))

  expect(wrapper.find('[data-testid="routine-android-capabilities"]').exists()).toBe(false)
  expect(wrapper.find('[data-testid="routine-memory-context"]').exists()).toBe(false)
  expect(wrapper.find('[data-testid="routine-pinned-device"]').exists()).toBe(false)
})
