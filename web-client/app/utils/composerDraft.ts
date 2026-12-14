export const COMPOSER_DRAFT_STORAGE_KEY = 'purrcy.composer.draft.v1'

function resolveStorage(storage?: Storage): Storage | null {
  if (storage) {
    return storage
  }
  if (typeof window !== 'undefined' && window.localStorage) {
    return window.localStorage
  }
  return null
}

export function loadComposerDraft(storage?: Storage): string {
  const target = resolveStorage(storage)
  if (!target) {
    return ''
  }
  try {
    return target.getItem(COMPOSER_DRAFT_STORAGE_KEY) ?? ''
  } catch {
    return ''
  }
}

export function saveComposerDraft(draft: string, storage?: Storage): void {
  const target = resolveStorage(storage)
  if (!target) {
    return
  }
  try {
    if (draft.length === 0) {
      target.removeItem(COMPOSER_DRAFT_STORAGE_KEY)
    } else {
      target.setItem(COMPOSER_DRAFT_STORAGE_KEY, draft)
    }
  } catch {
    // Ignore storage quota or private-mode restrictions
  }
}

export function clearComposerDraft(storage?: Storage): void {
  const target = resolveStorage(storage)
  if (!target) {
    return
  }
  try {
    target.removeItem(COMPOSER_DRAFT_STORAGE_KEY)
  } catch {
    // Ignore storage errors
  }
}
