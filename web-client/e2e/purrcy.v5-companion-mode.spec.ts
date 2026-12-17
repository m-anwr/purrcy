import { expect, test } from '@playwright/test'
import { ensureProviderConfigured, pairViaDeepLink } from './helpers'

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

  test('settings button opens drawer and mode setting switches interface', async ({
    page,
    request,
  }) => {
    await ensureProviderConfigured(request)
    await pairViaDeepLink(page, request, 'Companion Settings Device')

    await page.getByTestId('companion-settings-button').click()
    await expect(page.getByRole('heading', { name: 'Models & Providers' })).toBeVisible()
    await page.getByRole('radio', { name: /Chat Mode/ }).click()
    await page.keyboard.press('Escape')
    await expect(page.getByTestId('switch-to-companion-button')).toBeVisible()
  })
})
