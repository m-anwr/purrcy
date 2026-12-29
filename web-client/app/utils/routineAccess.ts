export const ANDROID_CAPABILITY_LABELS: Record<string, string> = {
  notifications: 'Notifications',
  device_status: 'Device status',
  location: 'Location',
  calendar: 'Calendar',
  contacts: 'Contacts',
  sms: 'SMS',
  call_log: 'Call log',
}

export const MEMORY_CONTEXT_LABEL = 'Memory & recent Timeline context'

export function formatAndroidCapability(capability: string): string {
  return ANDROID_CAPABILITY_LABELS[capability] ?? capability
}

export interface RoutineApprovalAccess {
  allowedAndroidCapabilities: string[]
  allowMemoryContext: boolean
  deviceId: string | null
}

const ROUTINE_ACCESS_APPROVAL_TOOLS = new Set(['routine_create', 'routine_edit'])

export function parseRoutineApprovalAccess(
  toolName: string | null | undefined,
  detail: string | null | undefined,
): RoutineApprovalAccess | null {
  if (!toolName || !detail || !ROUTINE_ACCESS_APPROVAL_TOOLS.has(toolName)) {
    return null
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(detail)
  }
  catch {
    return null
  }
  if (!parsed || typeof parsed !== 'object') {
    return null
  }
  const proposed = (parsed as Record<string, unknown>).proposed_settings
  if (!proposed || typeof proposed !== 'object') {
    return null
  }
  const record = proposed as Record<string, unknown>
  const allowedAndroidCapabilities = Array.isArray(record.allowed_android_capabilities)
    ? record.allowed_android_capabilities.filter(
        (item): item is string => typeof item === 'string' && item.trim().length > 0,
      )
    : []
  const allowMemoryContext = record.allow_memory_context === true
  const rawDeviceId = typeof record.device_id === 'string' ? record.device_id.trim() : ''
  const deviceId = rawDeviceId.length > 0 ? rawDeviceId : null

  if (allowedAndroidCapabilities.length === 0 && !allowMemoryContext && deviceId === null) {
    return null
  }
  return {
    allowedAndroidCapabilities,
    allowMemoryContext,
    deviceId,
  }
}
