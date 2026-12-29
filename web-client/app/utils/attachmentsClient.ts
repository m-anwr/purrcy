import type { AttachmentItem } from '../types/generated/types.gen'
import type { AuthorizedFetchFn } from './providersClient'

export const MAX_ATTACHMENTS = 10
export const MAX_UPLOAD_BYTES = 25 * 1024 * 1024
export const ACCEPTED_IMAGE_TYPES = ['image/jpeg', 'image/png', 'image/webp', 'image/gif']

export function isAcceptedImage(file: File): boolean {
  return ACCEPTED_IMAGE_TYPES.includes(file.type)
}

export function formatAttachmentSize(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function attachmentIconName(filename?: string, mimeType?: string): string {
  const safeName = filename ?? ''
  const ext = safeName.includes('.') ? (safeName.split('.').pop()?.toLowerCase() ?? '') : ''
  const mime = (mimeType ?? '').toLowerCase()
  if (mime.startsWith('image/') || ['jpg', 'jpeg', 'png', 'webp', 'gif'].includes(ext)) {
    return 'i-lucide-image'
  }
  if (mime === 'application/pdf' || ext === 'pdf') {
    return 'i-lucide-file-text'
  }
  if (
    ['xlsx', 'xls', 'csv', 'tsv', 'ods'].includes(ext)
    || mime.includes('spreadsheet')
    || mime === 'text/csv'
  ) {
    return 'i-lucide-file-spreadsheet'
  }
  if (
    ['py', 'ts', 'tsx', 'js', 'jsx', 'vue', 'json', 'yaml', 'yml', 'toml', 'xml', 'html', 'css', 'sh', 'rs', 'go', 'sql', 'md'].includes(ext)
    || mime.includes('json')
    || mime.includes('javascript')
  ) {
    return 'i-lucide-file-code'
  }
  if (['zip', 'tar', 'gz', '7z', 'rar'].includes(ext) || mime.includes('zip') || mime.includes('archive')) {
    return 'i-lucide-file-archive'
  }
  if (mime.startsWith('audio/') || ['mp3', 'wav', 'm4a', 'ogg', 'flac'].includes(ext)) {
    return 'i-lucide-file-audio'
  }
  if (mime.startsWith('video/') || ['mp4', 'mov', 'webm', 'mkv'].includes(ext)) {
    return 'i-lucide-file-video'
  }
  if (['doc', 'docx', 'txt', 'rtf', 'epub', 'pptx', 'ppt'].includes(ext) || mime.startsWith('text/')) {
    return 'i-lucide-file-text'
  }
  return 'i-lucide-file'
}

async function errorDetail(response: Response, fallback: string): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: string }
    return body.detail || fallback
  } catch {
    return fallback
  }
}

export async function uploadAttachment(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  file: Blob,
  filename?: string,
): Promise<AttachmentItem> {
  const headers: Record<string, string> = {
    'Content-Type': file.type || 'application/octet-stream',
  }
  const resolvedName = filename ?? (file instanceof File ? file.name : '')
  if (resolvedName) {
    headers['X-Attachment-Filename'] = encodeURIComponent(resolvedName)
  }
  // Buffer into memory before POST so Android WebView content:// URIs never fail
  // with ERR_UPLOAD_FILE_CHANGED / ERR_ACCESS_DENIED and 401 retries stay replayable.
  const body = await file.arrayBuffer()
  const response = await authorizedFetch(hostUrl, '/api/attachments', {
    method: 'POST',
    headers,
    body,
  })
  if (!response.ok) {
    throw new Error(await errorDetail(response, `Upload failed (${response.status})`))
  }
  return (await response.json()) as AttachmentItem
}

export async function deleteAttachment(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  attachmentId: string,
): Promise<void> {
  const response = await authorizedFetch(
    hostUrl,
    `/api/attachments/${encodeURIComponent(attachmentId)}`,
    { method: 'DELETE' },
  )
  if (!response.ok && response.status !== 404) {
    throw new Error(await errorDetail(response, `Delete failed (${response.status})`))
  }
}

export async function fetchAttachmentBlob(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  attachmentId: string,
): Promise<Blob | null> {
  const response = await authorizedFetch(
    hostUrl,
    `/api/attachments/${encodeURIComponent(attachmentId)}`,
    { method: 'GET', headers: { Accept: '*/*' } },
  )
  return response.ok ? await response.blob() : null
}
