import type { AttachmentItem } from '../types/generated/types.gen'
import type { AuthorizedFetchFn } from './providersClient'

export const MAX_ATTACHMENTS = 4
export const ACCEPTED_IMAGE_TYPES = ['image/jpeg', 'image/png', 'image/webp', 'image/gif']

export function isAcceptedImage(file: File): boolean {
  return ACCEPTED_IMAGE_TYPES.includes(file.type)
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
): Promise<AttachmentItem> {
  const response = await authorizedFetch(hostUrl, '/api/attachments', {
    method: 'POST',
    headers: { 'Content-Type': file.type || 'application/octet-stream' },
    body: file,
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
    { method: 'GET', headers: { Accept: 'image/*' } },
  )
  return response.ok ? await response.blob() : null
}
