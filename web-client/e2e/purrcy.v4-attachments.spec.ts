import { expect, test } from '@playwright/test'
import { ensureProviderConfigured, pairViaDeepLink, sendComposerPrompt } from './helpers'

// 1x1 PNG
const PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
  'base64',
)

test.describe.serial('Image attachments', () => {
  test('attach, preview, send, and see thumbnail with lightbox in the Timeline', async ({
    page,
    request,
  }) => {
    await ensureProviderConfigured(request)
    await pairViaDeepLink(page, request, 'Attachment Device')

    await page.getByTestId('composer-file-input').setInputFiles({
      name: 'pixel.png',
      mimeType: 'image/png',
      buffer: PNG,
    })
    await expect(page.getByTestId('composer-image')).toHaveCount(1)

    await sendComposerPrompt(page, 'What is in this image?')

    // Composer previews clear after send; bubble shows an authenticated thumbnail
    await expect(page.getByTestId('composer-image')).toHaveCount(0)
    const thumb = page.getByTestId('bubble-attachments').getByTestId('attachment-thumb')
    await expect(thumb).toBeVisible({ timeout: 15_000 })
    await expect(thumb.locator('img')).toBeVisible()

    await thumb.click()
    await expect(page.getByTestId('screenshot-lightbox')).toBeVisible()
    await page.getByTestId('screenshot-lightbox-close').click()
    await expect(page.getByTestId('screenshot-lightbox')).toBeHidden()
  })

  test('renders a Purrcy-attached image thumbnail in an assistant bubble and opens it in the lightbox', async ({
    page,
    request,
  }) => {
    await ensureProviderConfigured(request)
    await pairViaDeepLink(page, request, 'Assistant Attachment Device')

    await sendComposerPrompt(page, '[ATTACH_IMAGE_TEST]')

    const assistantBubble = page.locator('article[data-role="assistant"]').last()
    await expect(assistantBubble).toContainText('Here is the image I generated for you.', {
      timeout: 15_000,
    })
    const thumb = assistantBubble
      .getByTestId('bubble-attachments')
      .getByTestId('attachment-thumb')
    await expect(thumb).toBeVisible({ timeout: 15_000 })
    await expect(thumb.locator('img')).toBeVisible()

    await thumb.click()
    await expect(page.getByTestId('screenshot-lightbox')).toBeVisible()
    await page.getByTestId('screenshot-lightbox-close').click()
    await expect(page.getByTestId('screenshot-lightbox')).toBeHidden()
  })

  test('sends an image-only message without typing any text', async ({ page, request }) => {
    await ensureProviderConfigured(request)
    await pairViaDeepLink(page, request, 'Image Only Device')

    const sendBtn = page.getByRole('button', { name: 'Send', exact: true })
    await expect(sendBtn).toBeDisabled()

    await page.getByTestId('composer-file-input').setInputFiles({
      name: 'only-image.png',
      mimeType: 'image/png',
      buffer: PNG,
    })
    await expect(page.getByTestId('composer-image')).toHaveCount(1)
    await expect(sendBtn).toBeEnabled({ timeout: 15_000 })

    const assistantCountBefore = await page.locator('article[data-role="assistant"]').count()
    await sendBtn.click()

    await expect(page.getByTestId('composer-image')).toHaveCount(0)
    const userBubble = page.locator('article[data-role="user"]').last()
    const thumb = userBubble.getByTestId('bubble-attachments').getByTestId('attachment-thumb')
    await expect(thumb).toBeVisible({ timeout: 15_000 })
    await expect(thumb.locator('img')).toBeVisible()
    await expect(userBubble.locator('p[data-role="user"]')).toHaveCount(0)

    await expect(page.locator('article[data-role="assistant"]')).toHaveCount(
      assistantCountBefore + 1,
      { timeout: 15_000 },
    )
  })
})

test.describe.serial('Markdown rendering', () => {
  test('renders assistant headings, inline code, and GFM tables via Comark', async ({
    page,
    request,
  }) => {
    await ensureProviderConfigured(request)
    await pairViaDeepLink(page, request, 'Markdown Device')

    await sendComposerPrompt(page, '[MARKDOWN_TEST]')

    const assistantBubble = page
      .locator('article[data-role="assistant"] [data-testid="timeline-bubble-card"]')
      .last()
    await expect(assistantBubble.locator('h2')).toHaveText('What the page says', {
      timeout: 15_000,
    })
    await expect(assistantBubble.locator('table')).toBeVisible()
    await expect(assistantBubble.locator('th').first()).toHaveText('Feature')
    await expect(assistantBubble.locator('code')).toHaveText('linux-cachyos')
    await expect(assistantBubble.locator('img')).toHaveCount(0)
    const remoteImgLink = assistantBubble.locator('a[href="https://example.com/cachyos.png"]')
    await expect(remoteImgLink).toHaveText('CachyOS banner')
    await expect(remoteImgLink).toHaveAttribute('target', '_blank')
    await expect(remoteImgLink).toHaveAttribute('rel', 'noopener noreferrer')
  })
})
