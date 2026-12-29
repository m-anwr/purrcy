import { computed, onBeforeUnmount, reactive, ref } from 'vue'
import type { ImageLightboxState } from '../types/image'
import {
  MAX_ATTACHMENTS,
  MAX_UPLOAD_BYTES,
  deleteAttachment,
  fetchAttachmentBlob,
  isAcceptedImage,
  uploadAttachment,
} from '../utils/attachmentsClient'
import type { AuthorizedFetchFn } from '../utils/providersClient'

export interface ComposerAttachment {
  key: string
  kind: 'image' | 'file'
  filename: string
  byteSize: number
  mimeType: string
  previewUrl: string | null
  status: 'uploading' | 'ready' | 'error'
  attachmentId: string | null
  error: string | null
}

/** Backwards-compatible alias for staged composer attachments. */
export type ComposerImage = ComposerAttachment

export interface UseAttachmentsOptions {
  authorizedFetch: AuthorizedFetchFn
  hostUrl: () => string
  /** Called after an attachment is deleted so the Timeline can drop it. */
  onAttachmentRemoved?: (attachmentId: string) => void
}

export function useAttachments(options: UseAttachmentsOptions) {
  const composerImages = ref<ComposerAttachment[]>([])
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
    const withinLimit = files.filter(file => file.size <= MAX_UPLOAD_BYTES)
    if (withinLimit.length < files.length) {
      composerNotice.value = 'Files must be 25 MB or smaller.'
    }
    const room = MAX_ATTACHMENTS - composerImages.value.length
    if (withinLimit.length > room) {
      composerNotice.value = `You can attach up to ${MAX_ATTACHMENTS} files.`
    }
    for (const file of withinLimit.slice(0, Math.max(room, 0))) {
      const isImg = isAcceptedImage(file)
      const entry = reactive<ComposerAttachment>({
        key: crypto.randomUUID(),
        kind: isImg ? 'image' : 'file',
        filename: file.name || (isImg ? 'image.jpg' : 'attachment'),
        byteSize: file.size,
        mimeType: file.type || 'application/octet-stream',
        previewUrl: isImg ? URL.createObjectURL(file) : null,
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
          file.name,
        )
        entry.attachmentId = item.attachment_id
        if (item.kind === 'image' || item.kind === 'file') {
          entry.kind = item.kind
        }
        if (item.filename) {
          entry.filename = item.filename
        }
        if (item.mime_type) {
          entry.mimeType = item.mime_type
        }
        entry.status = 'ready'
      }
      catch (error) {
        entry.status = 'error'
        entry.error = error instanceof Error ? error.message : 'Upload failed'
        composerNotice.value = entry.error
      }
    }
  }

  function removeComposerImage(key: string): void {
    const idx = composerImages.value.findIndex(i => i.key === key)
    const entry = composerImages.value[idx]
    if (!entry) return
    composerImages.value.splice(idx, 1)
    if (!composerImages.value.some(i => i.status === 'error')) {
      composerNotice.value = null
    }
    if (entry.previewUrl) {
      URL.revokeObjectURL(entry.previewUrl)
    }
    if (entry.attachmentId) {
      void deleteAttachment(
        options.authorizedFetch,
        options.hostUrl(),
        entry.attachmentId,
      ).catch(() => {})
    }
  }

  function clearComposerImages(): void {
    for (const entry of composerImages.value) {
      if (entry.previewUrl) {
        URL.revokeObjectURL(entry.previewUrl)
      }
    }
    composerImages.value = []
  }

  function onFilePicked(event: Event): void {
    const input = event.target as HTMLInputElement
    void addImageFiles(Array.from(input.files ?? []))
    input.value = ''
  }

  function onPaste(event: ClipboardEvent): void {
    const files = Array.from(event.clipboardData?.files ?? [])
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
    addFiles: addImageFiles,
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
