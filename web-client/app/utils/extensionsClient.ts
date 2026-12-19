import type {
  ExtensionOperationResponse,
  ExtensionsListResponse,
  McpAutoApproveRequest,
  McpEnabledRequest,
  McpSecretRequest,
  SkillDisabledRequest,
} from '../types/generated/types.gen'
import type { AuthorizedFetchFn } from './providersClient'

async function extractErrorDetail(response: Response, fallback: string): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: string }
    if (body.detail) {
      return body.detail
    }
  }
  catch {
    // Ignore non-JSON error bodies
  }
  return `${fallback} (${response.status})`
}

export async function fetchExtensions(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
): Promise<ExtensionsListResponse> {
  const response = await authorizedFetch(hostUrl, '/api/extensions', { method: 'GET' })
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, 'Failed to load Extensions'))
  }
  return (await response.json()) as ExtensionsListResponse
}

async function postOperation(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  path: string,
  body: unknown,
  fallbackError: string,
): Promise<ExtensionOperationResponse> {
  const response = await authorizedFetch(hostUrl, path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, fallbackError))
  }
  return (await response.json()) as ExtensionOperationResponse
}

export function setSkillDisabled(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  name: string,
  body: SkillDisabledRequest,
): Promise<ExtensionOperationResponse> {
  return postOperation(
    authorizedFetch,
    hostUrl,
    `/api/extensions/skills/${encodeURIComponent(name)}/disabled`,
    body,
    'Failed to update skill',
  )
}

export async function removeSkill(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  name: string,
): Promise<void> {
  const response = await authorizedFetch(
    hostUrl,
    `/api/extensions/skills/${encodeURIComponent(name)}`,
    { method: 'DELETE' },
  )
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, 'Failed to remove skill'))
  }
}

export function setMcpServerEnabled(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  name: string,
  body: McpEnabledRequest,
): Promise<ExtensionOperationResponse> {
  return postOperation(
    authorizedFetch,
    hostUrl,
    `/api/extensions/mcp/${encodeURIComponent(name)}/enabled`,
    body,
    'Failed to update MCP server',
  )
}

export function setMcpAutoApprove(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  name: string,
  body: McpAutoApproveRequest,
): Promise<ExtensionOperationResponse> {
  return postOperation(
    authorizedFetch,
    hostUrl,
    `/api/extensions/mcp/${encodeURIComponent(name)}/auto-approve`,
    body,
    'Failed to update MCP server',
  )
}

export function setMcpSecret(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  name: string,
  body: McpSecretRequest,
): Promise<ExtensionOperationResponse> {
  return postOperation(
    authorizedFetch,
    hostUrl,
    `/api/extensions/mcp/${encodeURIComponent(name)}/secrets`,
    body,
    'Failed to save secret',
  )
}

export function refreshMcpTools(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  name: string,
): Promise<ExtensionOperationResponse> {
  return postOperation(
    authorizedFetch,
    hostUrl,
    `/api/extensions/mcp/${encodeURIComponent(name)}/refresh-tools`,
    {},
    'Failed to refresh tools',
  )
}

export async function removeMcpServer(
  authorizedFetch: AuthorizedFetchFn,
  hostUrl: string,
  name: string,
): Promise<void> {
  const response = await authorizedFetch(
    hostUrl,
    `/api/extensions/mcp/${encodeURIComponent(name)}`,
    { method: 'DELETE' },
  )
  if (!response.ok) {
    throw new Error(await extractErrorDetail(response, 'Failed to remove MCP server'))
  }
}