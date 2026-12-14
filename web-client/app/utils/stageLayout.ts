export type StageLayout = 'center' | 'dock' | 'pill'

export interface StageLayoutOption {
  id: StageLayout
  label: string
  description: string
}

export const DEFAULT_STAGE_LAYOUT: StageLayout = 'center'
export const STAGE_LAYOUT_STORAGE_KEY = 'purrcy.ui.stageLayout'

export const STAGE_LAYOUT_OPTIONS: readonly StageLayoutOption[] = [
  {
    id: 'center',
    label: 'Peeking Center Stage',
    description: 'Centered mascot peeking above the composer; collapses compactly for approvals.',
  },
  {
    id: 'dock',
    label: 'Companion Shelf Dock',
    description: 'Docked companion card flush above the composer with a top-aligned mascot.',
  },
  {
    id: 'pill',
    label: 'Anchored Floating Pill',
    description: 'Compact floating glass pill with an enlarged peeking mascot.',
  },
]

function isStageLayout(value: string | null): value is StageLayout {
  return value === 'center' || value === 'dock' || value === 'pill'
}

export function loadStageLayout(storage?: Storage | null): StageLayout {
  const target = storage ?? (typeof localStorage !== 'undefined' ? localStorage : null)
  if (!target) {
    return DEFAULT_STAGE_LAYOUT
  }
  const raw = target.getItem(STAGE_LAYOUT_STORAGE_KEY)
  return isStageLayout(raw) ? raw : DEFAULT_STAGE_LAYOUT
}

export function saveStageLayout(layout: StageLayout, storage?: Storage | null): void {
  const target = storage ?? (typeof localStorage !== 'undefined' ? localStorage : null)
  if (!target) {
    return
  }
  target.setItem(STAGE_LAYOUT_STORAGE_KEY, layout)
}
