import { computed, onBeforeUnmount, reactive, ref } from 'vue'
import type { ImageLightboxState } from '../types/image'
import {
  MAX_ATTACHMENTS,
  deleteAttachment,
  fetchAttachmentBlob,
  isAcceptedImage,
  uploadAttachment,
} from '../utils/attachmentsClient'
import type { AuthorizedFetchFn } from '../utils/providersClient'

export interface ComposerImage {
  key: string
  previewUrl: string
  status: 'uploading' | 'ready' | 'error'
  attachmentId: string | null
  error: string | null
}

export interface UseAttachmentsOptions {
  authorizedFetch: AuthorizedFetchFn
  hostUrl: () => string
  /** Called after an attachment is deleted so the Timeline can drop it. */
  onAttachmentRemoved?: (attachmentId: string) => void
}

export function useAttachments(options: UseAttachmentsOptions) {
  const composerImages = ref<ComposerImage[]>([])
  const fileInput = ref<HTMLInputElement | null>(null)
  const dragActive = ref(false)
  const lightboxImage = ref<ImageLightboxState | null>(null)
  const deletingAttachmentIds = ref<string[]>([])
  const attachmentDeleteErrors = ref<Record<string, string>>({})
  const composerNotice = ref<string | null>(null)

  const imagesUploading = computed(() => composerImages.value.some(i => i.status === 'uploading'))
  const readyAttachmentIds = computed(() =>
    composerImages.value.flatMap(i => (i.attachmentId ? [i.attachmentId] : [])),
  )

  async function addImageFiles(files: File[]): Promise<void> {
    composerNotice.value = null
    const images = files.filter(isAcceptedImage)
    if (images.length < files.length) {
      composerNotice.value = 'Only JPEG, PNG, WebP and GIF images can be attached.'
    }
    const room = MAX_ATTACHMENTS - composerImages.value.length
    if (images.length > room) {
      composerNotice.value = `You can attach up to ${MAX_ATTACHMENTS} images.`
    }
    for (const file of images.slice(0, Math.max(room, 0))) {
      const entry = reactive<ComposerImage>({
        key: crypto.randomUUID(),
        previewUrl: URL.createObjectURL(file),
        status: 'uploading',
        attachmentId: null,
        error: null,
      })
      composerImages.value.push(entry)
      try {
        const item = await uploadAttachment(
          options.authorizedFetch,
          options.hostUrl(),
          file,
        )
        entry.attachmentId = item.attachment_id
        entry.status = 'ready'
      }
      catch (error) {
        entry.status = 'error'
        entry.error = error instanceof Error ? error.message : 'Upload failed'
      }
    }
  }

  function removeComposerImage(key: string): void {
    const idx = composerImages.value.findIndex(i => i.key === key)
    const entry = composerImages.value[idx]
    if (!entry) return
    composerImages.value.splice(idx, 1)
    URL.revokeObjectURL(entry.previewUrl)
    if (entry.attachmentId) {
      void deleteAttachment(
        options.authorizedFetch,
        options.hostUrl(),
        entry.attachmentId,
      ).catch(() => {})
    }
  }

  function clearComposerImages(): void {
    for (const entry of composerImages.value) URL.revokeObjectURL(entry.previewUrl)
    composerImages.value = []
  }

  function onFilePicked(event: Event): void {
    const input = event.target as HTMLInputElement
    void addImageFiles(Array.from(input.files ?? []))
    input.value = ''
  }

  function onPaste(event: ClipboardEvent): void {
    const files = Array.from(event.clipboardData?.files ?? []).filter(isAcceptedImage)
    if (files.length) {
      event.preventDefault()
      void addImageFiles(files)
    }
  }

  function onDrop(event: DragEvent): void {
    dragActive.value = false
    const files = Array.from(event.dataTransfer?.files ?? [])
    if (files.length) void addImageFiles(files)
  }

  function loadAttachmentBlob(attachmentId: string): Promise<Blob | null> {
    return fetchAttachmentBlob(options.authorizedFetch, options.hostUrl(), attachmentId)
  }

  function openImage(url: string, attachmentId: string): void {
    lightboxImage.value = {
      url,
      alt: 'Attached image',
      caption: 'Attached image',
      attachmentId,
    }
  }

  async function handleDeleteAttachment(attachmentId: string): Promise<void> {
    if (deletingAttachmentIds.value.includes(attachmentId)) {
      return
    }
    deletingAttachmentIds.value = [...deletingAttachmentIds.value, attachmentId]
    const { [attachmentId]: _cleared, ...restErrors } = attachmentDeleteErrors.value
    attachmentDeleteErrors.value = restErrors
    try {
      await deleteAttachment(options.authorizedFetch, options.hostUrl(), attachmentId)
      options.onAttachmentRemoved?.(attachmentId)
      if (lightboxImage.value?.attachmentId === attachmentId) {
        lightboxImage.value = null
      }
    }
    catch (error) {
      attachmentDeleteErrors.value = {
        ...attachmentDeleteErrors.value,
        [attachmentId]: error instanceof Error ? error.message : 'Failed to delete attachment',
      }
    }
    finally {
      deletingAttachmentIds.value = deletingAttachmentIds.value.filter(id => id !== attachmentId)
    }
  }

  onBeforeUnmount(clearComposerImages)

  return {
    composerImages,
    composerNotice,
    fileInput,
    dragActive,
    lightboxImage,
    deletingAttachmentIds,
    attachmentDeleteErrors,
    imagesUploading,
    readyAttachmentIds,
    addImageFiles,
    removeComposerImage,
    clearComposerImages,
    onFilePicked,
    onPaste,
    onDrop,
    loadAttachmentBlob,
    openImage,
    handleDeleteAttachment,
  }
}
