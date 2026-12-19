import { expect, test } from '@playwright/test'
import { ensureProviderConfigured, pairViaDeepLink, sendComposerPrompt,
  switchToChatMode,
} from './helpers'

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
    await switchToChatMode(page)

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
    await expect(page.getByTestId('image-lightbox')).toBeVisible()
    await page.getByTestId('image-lightbox-close').click()
    await expect(page.getByTestId('image-lightbox')).toBeHidden()
  })

  test('renders a Purrcy-attached image thumbnail in an assistant bubble and opens it in the lightbox', async ({
    page,
    request,
  }) => {
    await ensureProviderConfigured(request)
    await pairViaDeepLink(page, request, 'Assistant Attachment Device')
    await switchToChatMode(page)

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
    await expect(page.getByTestId('image-lightbox')).toBeVisible()
    await page.getByTestId('image-lightbox-close').click()
    await expect(page.getByTestId('image-lightbox')).toBeHidden()
  })

  test('sends an image-only message without typing any text', async ({ page, request }) => {
    await ensureProviderConfigured(request)
    await pairViaDeepLink(page, request, 'Image Only Device')
    await switchToChatMode(page)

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

  test('deletes sent attachments from bubble and lightbox and persists across reload', async ({
    page,
    request,
  }) => {
    await ensureProviderConfigured(request)
    await pairViaDeepLink(page, request, 'Delete Attachment Device')
    await switchToChatMode(page)

    // 1. Delete from bubble on a message that also has text -> text remains, no placeholder
    await page.getByTestId('composer-file-input').setInputFiles({
      name: 'with-text.png',
      mimeType: 'image/png',
      buffer: PNG,
    })
    await expect(page.getByTestId('composer-image')).toHaveCount(1)
    await sendComposerPrompt(page, 'Keep this text after delete')

    const textBubble = page
      .locator('article[data-role="user"]')
      .filter({ hasText: 'Keep this text after delete' })
      .last()
    await expect(textBubble.getByTestId('attachment-thumb').locator('img')).toBeVisible({
      timeout: 15_000,
    })
    await textBubble.getByTestId('attachment-delete-btn').click()

    await expect(textBubble.getByTestId('bubble-attachments')).toHaveCount(0, { timeout: 15_000 })
    await expect(textBubble.locator('p[data-role="user"]')).toHaveText(
      'Keep this text after delete',
    )
    await expect(textBubble.getByTestId('attachment-removed-placeholder')).toHaveCount(0)

    // Wait for assistant turn to settle before sending the image-only message
    await expect(page.getByRole('button', { name: 'Send', exact: true })).toBeVisible({
      timeout: 15_000,
    })

    // 2. Delete from lightbox on an image-only message -> closes lightbox & shows placeholder
    const sendBtn = page.getByRole('button', { name: 'Send', exact: true })
    await page.getByTestId('composer-file-input').setInputFiles({
      name: 'delete-via-lightbox.png',
      mimeType: 'image/png',
      buffer: PNG,
    })
    await expect(sendBtn).toBeEnabled({ timeout: 15_000 })
    await sendBtn.click()

    const imageOnlyBubble = page.locator('article[data-role="user"]').last()
    const thumb = imageOnlyBubble.getByTestId('attachment-thumb')
    await expect(thumb.locator('img')).toBeVisible({ timeout: 15_000 })

    await thumb.click()
    await expect(page.getByTestId('image-lightbox')).toBeVisible()
    await page.getByTestId('image-lightbox-delete').click()

    await expect(page.getByTestId('image-lightbox')).toBeHidden({ timeout: 15_000 })
    await expect(imageOnlyBubble.getByTestId('bubble-attachments')).toHaveCount(0)
    await expect(imageOnlyBubble.getByTestId('attachment-removed-placeholder')).toHaveText(
      'Attachment removed',
    )

    // 3. Reload and confirm both deletions persist
    await page.reload()
    const reloadedTextBubble = page
      .locator('article[data-role="user"]')
      .filter({ hasText: 'Keep this text after delete' })
      .last()
    await expect(reloadedTextBubble).toBeVisible({ timeout: 15_000 })
    await expect(reloadedTextBubble.getByTestId('bubble-attachments')).toHaveCount(0)
    await expect(reloadedTextBubble.getByTestId('attachment-removed-placeholder')).toHaveCount(0)

    const reloadedImageOnlyBubble = page.locator('article[data-role="user"]').last()
    await expect(reloadedImageOnlyBubble.getByTestId('bubble-attachments')).toHaveCount(0)
    await expect(reloadedImageOnlyBubble.getByTestId('attachment-removed-placeholder')).toHaveText(
      'Attachment removed',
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
    await switchToChatMode(page)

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

  test('long inline code in list items wraps without horizontal scroll in both modes', async ({
    page,
    request,
  }) => {
    await ensureProviderConfigured(request)
    await pairViaDeepLink(page, request, 'Long Code Device')
    await page.setViewportSize({ width: 390, height: 844 })
    await switchToChatMode(page)

    await sendComposerPrompt(page, '[LONG_CODE_TEST]')
    const bubble = page
      .locator('article[data-role="assistant"] [data-testid="timeline-bubble-card"]')
      .last()
    const longCode = bubble.locator('ol li code').first()
    await expect(longCode).toBeVisible({ timeout: 15_000 })

    // Timeline scroller must not gain horizontal overflow
    const timeline = page.locator('section[aria-label="Timeline"]')
    await expect
      .poll(() => timeline.evaluate(el => el.scrollWidth - el.clientWidth))
      .toBeLessThanOrEqual(0)
    const codeBox = await longCode.boundingBox()
    const bubbleBox = await bubble.boundingBox()
    expect(codeBox).not.toBeNull()
    expect(bubbleBox).not.toBeNull()
    expect(codeBox!.x + codeBox!.width).toBeLessThanOrEqual(bubbleBox!.x + bubbleBox!.width + 1)

    // Companion Reading Sheet renders the same markdown without overflow
    await page.getByTestId('switch-to-companion-button').click()
    await page.getByTestId('read-more-button').click()
    const sheet = page.getByTestId('reading-sheet')
    await expect(sheet).toBeVisible()
    await expect(sheet.getByTestId('reading-sheet-markdown').locator('ol li code').first()).toBeVisible()
    const sheetScroller = sheet.locator('div.overflow-y-auto')
    await expect
      .poll(() => sheetScroller.evaluate(el => el.scrollWidth - el.clientWidth))
      .toBeLessThanOrEqual(0)
  })
})
