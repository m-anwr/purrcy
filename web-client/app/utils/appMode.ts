export type AppMode = 'companion' | 'chat'

export interface AppModeOption {
  id: AppMode
  label: string
  description: string
}

export const DEFAULT_APP_MODE: AppMode = 'companion'
export const APP_MODE_STORAGE_KEY = 'purrcy.ui.appMode'

export const APP_MODE_OPTIONS: readonly AppModeOption[] = [
  {
    id: 'companion',
    label: 'Companion Mode',
    description: 'Big mascot, short response box below it, and a Reading Sheet for long answers.',
  },
  {
    id: 'chat',
    label: 'Chat Mode',
    description: 'Full Timeline of chat bubbles with the Floating Status Stage.',
  },
]

function isAppMode(value: string | null): value is AppMode {
  return value === 'companion' || value === 'chat'
}

export function loadAppMode(storage?: Storage | null): AppMode {
  const target = storage ?? (typeof localStorage !== 'undefined' ? localStorage : null)
  if (!target) {
    return DEFAULT_APP_MODE
  }
  const raw = target.getItem(APP_MODE_STORAGE_KEY)
  return isAppMode(raw) ? raw : DEFAULT_APP_MODE
}

export function saveAppMode(mode: AppMode, storage?: Storage | null): void {
  const target = storage ?? (typeof localStorage !== 'undefined' ? localStorage : null)
  if (!target) {
    return
  }
  target.setItem(APP_MODE_STORAGE_KEY, mode)
}
