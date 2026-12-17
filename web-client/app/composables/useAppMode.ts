import {
  APP_MODE_OPTIONS,
  DEFAULT_APP_MODE,
  loadAppMode,
  saveAppMode,
  type AppMode,
} from '~/utils/appMode'

export function useAppMode() {
  const mode = useState<AppMode>('purrcy:appMode', () =>
    typeof window !== 'undefined' ? loadAppMode() : DEFAULT_APP_MODE,
  )

  function setMode(next: AppMode): void {
    mode.value = next
    saveAppMode(next)
  }

  return {
    mode,
    options: APP_MODE_OPTIONS,
    setMode,
  }
}
