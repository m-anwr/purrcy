import { expect, test } from '@playwright/test'
import { pairViaDeepLink } from './helpers'

test('Notifications card offers explicit opt-in and the push service worker registers', async ({
  page,
  request,
}) => {
  // Simulate a granted permission and count any requestPermission call so we can
  // prove the app never auto-prompts (headless Chromium denies by default).
  await page.addInitScript(() => {
    const w = window as unknown as { __purrcyPermissionCalls: number }
    w.__purrcyPermissionCalls = 0
    Object.defineProperty(Notification, 'permission', {
      configurable: true,
      get: () => 'granted',
    })
    Notification.requestPermission = () => {
      w.__purrcyPermissionCalls += 1
      return Promise.resolve('granted' as NotificationPermission)
    }
  })

  await pairViaDeepLink(page, request, 'Push Device')

  // The production service worker registers and carries the Web Push handlers.
  const swActive = await page.evaluate(async () => {
    const registration = await navigator.serviceWorker.ready
    return Boolean(registration.active)
  })
  expect(swActive).toBe(true)
  const pushScript = await page.request.get('/push-sw.js')
  expect(pushScript.ok()).toBeTruthy()
  expect(await pushScript.text()).toContain("addEventListener('push'")

  // Permission was granted by the test harness, never requested by the app.
  expect(await page.evaluate(() => Notification.permission)).toBe('granted')
  expect(
    await page.evaluate(
      () => (window as unknown as { __purrcyPermissionCalls: number }).__purrcyPermissionCalls,
    ),
  ).toBe(0)

  await page.getByRole('button', { name: 'Settings', exact: true }).click()
  await page.getByRole('tab', { name: 'Devices', exact: true }).click()

  const card = page.getByTestId('push-card')
  await expect(card).toBeVisible()
  await expect(page.getByTestId('push-state')).toHaveText('Off')
  await expect(page.getByTestId('push-enable')).toBeVisible()

  // Opening the card still never requests permission or subscribes on its own.
  expect(
    await page.evaluate(
      () => (window as unknown as { __purrcyPermissionCalls: number }).__purrcyPermissionCalls,
    ),
  ).toBe(0)
})
