import { expect, test } from '@playwright/test'
import { COMPLETED_DISMISS_MS } from '../app/utils/timeline'
import {
  ensureProviderConfigured,
  pairViaDeepLink,
  releaseGate,
  sendComposerPrompt,
} from './helpers'

test.describe.serial('Companion Mode', () => {
  test('default companion view, caption response, Reading Sheet, petting, and mode switch', async ({
    page,
    request,
  }) => {
    await ensureProviderConfigured(request)
    await pairViaDeepLink(page, request, 'Companion Device')

    await expect(page.getByTestId('companion-mascot')).toBeVisible()
    await expect(page.getByTestId('response-box')).toBeVisible()
    await expect(page.getByTestId('companion-status-pill')).toBeVisible()

    // Type a draft that should carry across a mode switch
    const textarea = page.getByTestId('composer-textarea')
    await textarea.fill('keep this draft')
    await page.getByTestId('switch-to-chat-button').click()
    await expect(page.getByTestId('switch-to-companion-button')).toBeVisible()
    await expect(page.locator('footer textarea')).toHaveValue('keep this draft')
    await page.getByTestId('switch-to-companion-button').click()
    await expect(page.getByTestId('companion-mascot')).toBeVisible()
    await expect(page.getByTestId('composer-textarea')).toHaveValue('keep this draft')

    await page.getByTestId('composer-textarea').fill('[CAPTION_TEST]')
    await page.getByRole('button', { name: 'Send', exact: true }).click()

    await expect(page.getByTestId('response-caption')).toContainText(
      'Short caption for companion.',
      { timeout: 15_000 },
    )
    await expect(page.getByTestId('read-more-button')).toBeVisible()

    await page.getByTestId('read-more-button').click()
    await expect(page.getByTestId('reading-sheet')).toBeVisible()
    await expect(page.getByTestId('docked-cat-badge')).toBeVisible()
    await expect(page.getByTestId('reading-sheet-markdown')).toContainText('Long answer')
    await expect(page.getByTestId('reading-sheet-markdown')).toContainText('Full details here.')

    await page.getByTestId('collapse-sheet-button').click()
    await expect(page.getByTestId('reading-sheet')).toBeHidden()
    await expect(page.getByTestId('response-caption')).toBeVisible()

    // Petting switches pose and returns after linger
    const mascot = page.getByTestId('companion-mascot')
    await mascot.dispatchEvent('pointerdown', { pointerType: 'mouse', button: 0 })
    await expect(mascot).toHaveAttribute('data-petted', 'true')
    await expect(mascot).toHaveAttribute('data-pose', 'happy')
    await mascot.dispatchEvent('pointerup')
    await expect(mascot).toHaveAttribute('data-petted', 'false', { timeout: 5000 })
  })

  test('background task running shows tappable pill that toggles the tray and auto-closes on completion', async ({
    page,
    request,
  }) => {
    await ensureProviderConfigured(request)
    await pairViaDeepLink(page, request, 'Companion Background Device')

    // Spawn a Shell Task and approve it before launch
    await sendComposerPrompt(page, '[BG_SHELL_SPAWN:gate=e2e-companion-shell,title=Run Companion shell job]')
    const approvalCard = page.getByTestId('approval-gate-card')
    await expect(approvalCard).toBeVisible()
    await approvalCard.getByTestId('approval-approve-btn').click()
    await expect(page.getByTestId('response-caption')).toContainText(
      'Started background shell task: Run Companion shell job.',
      { timeout: 15_000 },
    )

    // No foreground Turn is active; the pill is tappable and shows the count
    const pill = page.getByTestId('companion-status-pill')
    await expect(pill).toContainText('1 bg')
    await expect(page.getByTestId('background-task-tray')).toHaveCount(0)

    // Tap pill -> tray opens with the task; tap again -> tray closes
    await pill.click()
    const tray = page.getByTestId('background-task-tray')
    await expect(tray).toBeVisible()
    await expect(tray.getByTestId('background-task-item')).toContainText('Run Companion shell job')
    await pill.click()
    await expect(page.getByTestId('background-task-tray')).toHaveCount(0)

    // Release the Shell Task -> reactive follow-up Turn arrives; pill returns to plain label
    await releaseGate(request, 'e2e-companion-shell')
    await expect(page.getByTestId('response-caption')).toContainText(
      'Background task update',
      { timeout: 15_000 },
    )
    await expect(pill).not.toContainText('bg')
  })

  test('switching to chat mode auto-scrolls the Timeline to the latest message', async ({
    page,
    request,
  }) => {
    await ensureProviderConfigured(request)
    await pairViaDeepLink(page, request, 'Companion Scroll Device')

    // Build enough history in companion mode that the Timeline must scroll
    const filler = 'Lorem ipsum dolor sit amet, consectetur adipiscing elit. '.repeat(6)
    for (let i = 1; i <= 6; i += 1) {
      await sendComposerPrompt(page, `filler-${i} ${filler}`)
      await expect(page.getByTestId('response-caption')).toContainText(`filler-${i}`, {
        timeout: 15_000,
      })
    }

    // Let the "All done!" stage dismiss first: its timer emits a state change
    // that would scroll the Timeline incidentally and mask a missing auto-scroll.
    await page.waitForTimeout(COMPLETED_DISMISS_MS + 300)

    await page.getByTestId('switch-to-chat-button').click()
    const timeline = page.locator('section[aria-label="Timeline"]')
    await expect(timeline).toBeVisible()
    const metrics = await timeline.evaluate(el => ({
      scrollHeight: el.scrollHeight,
      clientHeight: el.clientHeight,
    }))
    expect(metrics.scrollHeight).toBeGreaterThan(metrics.clientHeight)
    await expect
      .poll(
        () => timeline.evaluate(el => el.scrollHeight - el.clientHeight - el.scrollTop),
        { timeout: 2_000 },
      )
      .toBeLessThanOrEqual(4)
  })

  test('settings button opens drawer and mode setting switches interface', async ({
    page,
    request,
  }) => {
    await ensureProviderConfigured(request)
    await pairViaDeepLink(page, request, 'Companion Settings Device')

    await page.getByTestId('companion-settings-button').click()
    await page.getByRole('tab', { name: 'Models', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'Models & Providers' })).toBeVisible()
    await page.getByRole('tab', { name: 'Appearance', exact: true }).click()
    await page.getByRole('radio', { name: /Chat Mode/ }).click()
    await page.keyboard.press('Escape')
    await expect(page.getByTestId('switch-to-companion-button')).toBeVisible()
  })
})
