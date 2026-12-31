import { ref, type ComputedRef, type Ref } from 'vue'
import type { McpServerExtensionItem, SkillExtensionItem } from '../types/generated/types.gen'
import type { AuthorizedFetchFn } from '../utils/hostHttpClient'
import {
  fetchExtensions,
  refreshMcpTools,
  removeMcpServer,
  removeSkill,
  setMcpAutoApprove,
  setMcpSecret,
  setMcpServerEnabled,
  setSkillDisabled,
} from '../utils/extensionsClient'

export interface UseExtensionsSettingsOptions {
  activeHostUrl: Ref<string> | ComputedRef<string>
  isPaired: ComputedRef<boolean>
  authorizedFetch: AuthorizedFetchFn
}

export function useExtensionsSettings(options: UseExtensionsSettingsOptions) {
  const skills = ref<SkillExtensionItem[]>([])
  const mcpServers = ref<McpServerExtensionItem[]>([])
  const loading = ref(false)
  const error = ref<string | null>(null)
  const busyName = ref<string | null>(null)

  async function load() {
    if (!options.isPaired.value) {
      skills.value = []
      mcpServers.value = []
      return
    }
    loading.value = true
    error.value = null
    try {
      const response = await fetchExtensions(options.authorizedFetch, options.activeHostUrl.value)
      skills.value = response.skills ?? []
      mcpServers.value = response.mcp_servers ?? []
    }
    catch (err) {
      error.value = err instanceof Error ? err.message : 'Unable to load Extensions'
    }
    finally {
      loading.value = false
    }
  }

  async function runAction(name: string, action: () => Promise<unknown>) {
    busyName.value = name
    error.value = null
    try {
      await action()
      await load()
    }
    catch (err) {
      error.value = err instanceof Error ? err.message : 'Unable to update Extension'
    }
    finally {
      busyName.value = null
    }
  }

  const handleSetSkillDisabled = (name: string, disabled: boolean) =>
    runAction(name, () => setSkillDisabled(options.authorizedFetch, options.activeHostUrl.value, name, { disabled }))

  const handleRemoveSkill = (name: string) =>
    runAction(name, () => removeSkill(options.authorizedFetch, options.activeHostUrl.value, name))

  const handleSetMcpEnabled = (name: string, enabled: boolean) =>
    runAction(name, () => setMcpServerEnabled(options.authorizedFetch, options.activeHostUrl.value, name, { enabled }))

  const handleSetMcpAutoApprove = (name: string, value: boolean) =>
    runAction(name, () =>
      setMcpAutoApprove(options.authorizedFetch, options.activeHostUrl.value, name, { auto_approve_readonly: value }))

  const handleSetMcpSecret = (name: string, envName: string, value: string) =>
    runAction(name, () =>
      setMcpSecret(options.authorizedFetch, options.activeHostUrl.value, name, { env_name: envName, value }))

  const handleRefreshMcpTools = (name: string) =>
    runAction(name, () => refreshMcpTools(options.authorizedFetch, options.activeHostUrl.value, name))

  const handleRemoveMcpServer = (name: string) =>
    runAction(name, () => removeMcpServer(options.authorizedFetch, options.activeHostUrl.value, name))

  return {
    skills,
    mcpServers,
    loading,
    error,
    busyName,
    load,
    handleSetSkillDisabled,
    handleRemoveSkill,
    handleSetMcpEnabled,
    handleSetMcpAutoApprove,
    handleSetMcpSecret,
    handleRefreshMcpTools,
    handleRemoveMcpServer,
  }
}
