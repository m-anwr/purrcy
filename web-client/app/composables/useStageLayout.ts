import {
  DEFAULT_STAGE_LAYOUT,
  STAGE_LAYOUT_OPTIONS,
  loadStageLayout,
  saveStageLayout,
  type StageLayout,
} from '~/utils/stageLayout'

export function useStageLayout() {
  const layout = useState<StageLayout>('purrcy:stageLayout', () =>
    typeof window !== 'undefined' ? loadStageLayout() : DEFAULT_STAGE_LAYOUT,
  )

  function setStageLayout(next: StageLayout): void {
    layout.value = next
    saveStageLayout(next)
  }

  return {
    layout,
    options: STAGE_LAYOUT_OPTIONS,
    setStageLayout,
  }
}
