<template>
  <div data-testid="agent-access-settings">
    <div v-if="loading" class="rounded-[10px] border border-[var(--app-border)] bg-[var(--app-surface-bg)] px-3.5 py-3 text-[11px] text-[var(--app-text-muted)]">
      正在读取连接信息...
    </div>

    <div v-else-if="forbidden" class="rounded-[10px] border border-[var(--app-border)] bg-[var(--app-surface-bg)] px-3.5 py-3">
      <div class="text-[13px] font-medium text-[var(--app-text-primary)]">只能在本机查看</div>
      <div class="mt-0.5 text-[11px] leading-relaxed text-[var(--app-text-muted)]">MCP 地址和访问令牌只在运行本应用的这台电脑上显示和修改。</div>
    </div>

    <div v-else-if="loadError" class="rounded-[10px] border border-[var(--app-border)] bg-[var(--app-surface-bg)] px-3.5 py-3">
      <div class="flex items-start justify-between gap-3">
        <ErrorNotice :message="loadError" compact manual class="min-w-0 flex-1 text-[11px] text-[var(--danger-color)]" />
        <button type="button" :class="secondaryButtonClass" @click="loadConnection">重试</button>
      </div>
    </div>

    <div v-else class="divide-y divide-[var(--app-border-soft)] overflow-hidden rounded-[10px] border border-[var(--app-border)] bg-[var(--app-surface-bg)]">
      <!-- MCP address -->
      <div class="px-3.5 py-3">
        <div class="flex flex-col gap-2">
          <div class="flex items-start justify-between gap-2">
            <div class="min-w-0 flex-1">
              <div class="text-[13px] font-medium text-[var(--app-text-primary)]">MCP 地址</div>
              <div class="mt-0.5 text-[11px] leading-relaxed text-[var(--app-text-muted)]">Claude Code、Codex、Cursor 等 MCP 客户端通过 HTTP 连接这个地址，请求要带访问令牌。</div>
            </div>
            <button type="button" :class="secondaryButtonClass" :disabled="!mcpUrl" @click="copyText('mcp-url', mcpUrl)">
              {{ copiedKey === 'mcp-url' ? '已复制' : '复制' }}
            </button>
          </div>
          <pre :class="codeBlockClass">{{ mcpUrl || '—' }}</pre>
        </div>
      </div>

      <!-- Access token -->
      <div class="px-3.5 py-3">
        <div class="flex flex-col gap-2">
          <div class="flex flex-col gap-1.5 sm:flex-row sm:items-start sm:justify-between">
            <div class="min-w-0 flex-1">
              <div class="flex items-center gap-1.5">
                <span class="text-[13px] font-medium text-[var(--app-text-primary)]">访问令牌</span>
                <span
                  v-if="tokenFromEnv"
                  class="rounded-full bg-[var(--app-surface-muted)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--app-text-secondary)]"
                >环境变量</span>
              </div>
              <div class="mt-0.5 text-[11px] leading-relaxed text-[var(--app-text-muted)]">
                令牌只能用于 /mcp，不能访问其余接口。客户端在请求头里带上 Authorization: Bearer &lt;令牌&gt;。
              </div>
            </div>
            <div class="flex shrink-0 items-center gap-1.5">
              <button type="button" :class="secondaryButtonClass" :disabled="tokenBusy" :aria-pressed="tokenRevealed" @click="toggleTokenReveal">
                {{ tokenRevealed ? '隐藏' : '显示' }}
              </button>
              <button type="button" :class="secondaryButtonClass" :disabled="tokenBusy" @click="copyToken">
                {{ copiedKey === 'token' ? '已复制' : '复制' }}
              </button>
              <button
                type="button"
                :class="dangerButtonClass"
                :disabled="tokenFromEnv || rotating || confirmingRotate"
                :title="tokenFromEnv ? '令牌由环境变量指定，不能在这里重新生成' : '生成新令牌，旧令牌立即失效'"
                @click="startRotate"
              >
                重新生成
              </button>
            </div>
          </div>
          <pre :class="codeBlockClass" data-testid="agent-access-token">{{ displayToken }}</pre>

          <div
            v-if="confirmingRotate"
            class="flex flex-col gap-2 rounded-[6px] border border-[var(--app-border)] bg-[var(--app-surface-soft)] px-2.5 py-2 sm:flex-row sm:items-center sm:justify-between"
            role="alertdialog"
            aria-label="确认重新生成访问令牌"
          >
            <div class="min-w-0 flex-1 text-[11px] leading-relaxed" :style="warningTextStyle">
              旧令牌会立即失效，已经配置好的客户端都要换成新令牌才能继续连接。
            </div>
            <div class="flex shrink-0 items-center gap-1.5">
              <button type="button" :class="secondaryButtonClass" :disabled="rotating" @click="confirmingRotate = false">取消</button>
              <button
                type="button"
                class="rounded-[6px] bg-[var(--danger-color)] px-2 py-1 text-[12px] font-medium text-white transition hover:brightness-95 disabled:cursor-not-allowed disabled:opacity-50"
                :disabled="rotating"
                @click="rotateToken"
              >
                {{ rotating ? '生成中...' : '确认重新生成' }}
              </button>
            </div>
          </div>

          <div v-if="tokenFromEnv" class="text-[11px] leading-relaxed text-[var(--app-text-secondary)]">
            令牌由环境变量 WECHAT_TOOL_MCP_TOKEN 指定，要更换请修改环境变量后重启应用。
          </div>
          <div v-if="tokenMessage" class="text-[11px] leading-relaxed text-[var(--app-accent)]" role="status">{{ tokenMessage }}</div>
          <ErrorNotice v-if="tokenError" :message="tokenError" compact manual class="text-[11px] text-[var(--danger-color)]" />
        </div>
      </div>

      <!-- Client setup snippets -->
      <div class="px-3.5 py-3">
        <div class="flex flex-col gap-2.5 sm:flex-row sm:items-center sm:justify-between">
          <div class="min-w-0 flex-1">
            <div class="text-[13px] font-medium text-[var(--app-text-primary)]">客户端配置</div>
            <div class="mt-0.5 text-[11px] leading-relaxed text-[var(--app-text-muted)]">复制按钮总会带上完整令牌；令牌隐藏时，这里不显示完整令牌。</div>
          </div>
          <div class="flex w-full shrink-0 overflow-hidden rounded-[6px] border border-[var(--app-border)] bg-[var(--app-surface-bg)] sm:w-auto" role="tablist" aria-label="MCP 客户端">
            <button
              v-for="(tab, index) in displayTabs"
              :key="tab.key"
              type="button"
              role="tab"
              :aria-selected="currentTab?.key === tab.key"
              class="agent-access-focus flex-1 whitespace-nowrap px-2.5 py-1.5 text-[12px] transition sm:flex-none"
              :class="[
                index > 0 ? 'border-l border-[var(--app-border)]' : '',
                currentTab?.key === tab.key ? 'bg-[var(--app-surface-muted)] text-[var(--app-accent)]' : 'text-[var(--app-text-secondary)] hover:bg-[var(--app-neutral-btn-hover)]',
              ]"
              @click="activeTab = tab.key"
            >
              {{ tab.label }}
            </button>
          </div>
        </div>

        <div v-if="currentTab" class="mt-2.5" role="tabpanel">
          <div class="text-[11px] leading-relaxed text-[var(--app-text-secondary)]">{{ currentTab.hint }}</div>
          <div v-for="block in currentTab.blocks" :key="block.key" class="mt-2">
            <div class="flex items-center justify-between gap-2">
              <span class="min-w-0 truncate text-[11px] font-medium text-[var(--app-text-secondary)]">{{ block.label }}</span>
              <button type="button" :class="secondaryButtonClass" :disabled="tokenBusy && block.usesToken" @click="copySnippet(block)">
                {{ copiedKey === block.key ? '已复制' : '复制' }}
              </button>
            </div>
            <pre :class="[codeBlockClass, 'mt-1 max-h-[220px]']">{{ block.text }}</pre>
          </div>
        </div>
      </div>

      <!-- Extra allowed hosts for /mcp -->
      <div class="px-3.5 py-3">
        <div class="min-w-0">
          <div class="text-[13px] font-medium text-[var(--app-text-primary)]">/mcp 额外允许的 Host</div>
          <div class="mt-0.5 text-[11px] leading-relaxed text-[var(--app-text-muted)]">
            远程 agent 经你自己开的加密隧道（tailscale serve、ssh -L、cloudflared）连到本机端口。把隧道的主机名加到这里，它就能通过 /mcp 的 Host 检查；其余接口仍然只允许本机访问。
          </div>
        </div>

        <div class="mt-2 flex flex-wrap gap-1.5" aria-label="已允许的 Host">
          <span
            v-for="host in envHosts"
            :key="`env-${host}`"
            class="inline-flex max-w-full items-center gap-1.5 rounded-[6px] border border-[var(--app-border)] bg-[var(--app-surface-soft)] px-2 py-1 text-[11px] text-[var(--app-text-primary)]"
            title="由环境变量指定，不能在这里移除"
          >
            <span class="min-w-0 truncate font-mono">{{ host }}</span>
            <span class="shrink-0 text-[10px] text-[var(--app-text-muted)]">环境变量</span>
          </span>
          <span
            v-for="host in savedHosts"
            :key="`saved-${host}`"
            class="inline-flex max-w-full items-center gap-1 rounded-[6px] border border-[var(--app-border)] bg-[var(--app-surface-soft)] py-1 pl-2 pr-1 text-[11px] text-[var(--app-text-primary)]"
          >
            <span class="min-w-0 truncate font-mono">{{ host }}</span>
            <button
              type="button"
              class="agent-access-focus flex h-4 w-4 shrink-0 items-center justify-center rounded-[4px] text-[var(--app-text-muted)] transition hover:bg-[var(--app-neutral-btn-hover)] hover:text-[var(--danger-color)] disabled:cursor-not-allowed disabled:opacity-50"
              :disabled="hostsSaving"
              :aria-label="`移除 ${host}`"
              :title="`移除 ${host}`"
              @click="removeHost(host)"
            >
              <svg class="h-[10px] w-[10px]" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true">
                <path d="M6 6l12 12M18 6L6 18" />
              </svg>
            </button>
          </span>
          <span v-if="!envHosts.length && !savedHosts.length" class="text-[11px] text-[var(--app-text-muted)]">暂无，只接受本机地址。</span>
        </div>

        <div class="mt-2 flex flex-col gap-1.5 sm:flex-row sm:items-center">
          <input
            v-model="hostInput"
            type="text"
            spellcheck="false"
            autocomplete="off"
            aria-label="新增允许的 Host"
            class="min-w-0 flex-1 rounded-[6px] border border-[var(--app-input-border)] bg-[var(--app-input-bg)] px-2.5 py-1.5 text-[12px] text-[var(--app-text-primary)] outline-none transition placeholder:text-[var(--app-text-faint)] focus:border-[var(--app-accent)] focus:ring-1 focus:ring-[var(--app-accent)]/30"
            placeholder="主机名或 主机名:端口，例如 mac.example.ts.net"
            :disabled="hostsSaving"
            @keyup.enter="addHosts"
          />
          <button type="button" :class="secondaryButtonClass" :disabled="hostsSaving || !hostInput.trim()" @click="addHosts">
            {{ hostsSaving ? '保存中...' : '添加' }}
          </button>
        </div>
        <div class="mt-1.5 text-[11px] leading-relaxed text-[var(--app-text-muted)]">远程客户端的地址是「隧道地址 + /mcp」，同样要带访问令牌。</div>
        <ErrorNotice v-if="hostsError" :message="hostsError" compact manual class="mt-1.5 text-[11px] text-[var(--danger-color)]" />
      </div>

      <!-- API docs -->
      <div class="px-3.5 py-3">
        <div class="flex items-center justify-between gap-3">
          <div class="min-w-0 flex-1">
            <div class="text-[13px] font-medium text-[var(--app-text-primary)]">HTTP 接口</div>
            <div class="mt-0.5 text-[11px] leading-relaxed text-[var(--app-text-muted)]">后端接口说明。除 /mcp 外，这些接口只接受本机请求。</div>
          </div>
          <a
            :href="docsUrl || undefined"
            target="_blank"
            rel="noopener noreferrer"
            :class="[secondaryButtonClass, 'whitespace-nowrap', !docsUrl ? 'pointer-events-none opacity-50' : '']"
            :aria-disabled="!docsUrl"
            @click.prevent="openDocs"
          >
            接口文档 (Swagger)
          </a>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { buildAgentAccessSnippets, maskAccessToken, parseHostList } from '~/lib/api-settings'

const apiBase = useApiBase()

const secondaryButtonClass = 'agent-access-focus shrink-0 rounded-[6px] border border-[var(--app-border)] bg-[var(--app-neutral-btn-bg)] px-2 py-1 text-[12px] text-[var(--app-text-primary)] transition hover:bg-[var(--app-neutral-btn-hover)] disabled:cursor-not-allowed disabled:opacity-50'
const dangerButtonClass = secondaryButtonClass.replace('text-[var(--app-text-primary)]', 'text-[var(--danger-color)]')
const codeBlockClass = 'scrollbar-custom overflow-auto rounded-[6px] bg-[var(--app-surface-soft)] px-2.5 py-2 text-[11px] leading-relaxed text-[var(--app-text-primary)] whitespace-pre-wrap break-all'
const warningTextStyle = 'color: color-mix(in srgb, var(--warning-color) 70%, var(--app-text-primary));'

const loading = ref(true)
const forbidden = ref(false)
const loadError = ref('')
const connection = ref(null)

const token = ref('')
const tokenRevealed = ref(false)
const tokenBusy = ref(false)
const tokenError = ref('')
const tokenMessage = ref('')
const confirmingRotate = ref(false)
const rotating = ref(false)

const hostInput = ref('')
const hostsSaving = ref(false)
const hostsError = ref('')

const activeTab = ref('claude-code')
const copiedKey = ref('')
let copiedTimer = null

const stringList = (value) => (Array.isArray(value) ? value.map((item) => String(item || '').trim()).filter(Boolean) : [])

const mcpUrl = computed(() => String(connection.value?.mcpUrl || '').trim())
const docsUrl = computed(() => String(connection.value?.docsUrl || '').trim())
const tokenFromEnv = computed(() => connection.value?.tokenSource === 'env')
const savedHosts = computed(() => stringList(connection.value?.mcpAllowedHosts))
const envHosts = computed(() => stringList(connection.value?.mcpAllowedHostsEnv))

const displayToken = computed(() => (tokenRevealed.value && token.value ? token.value : maskAccessToken(token.value)))

const snippetOptions = (tokenValue) => ({
  mcpUrl: mcpUrl.value,
  token: tokenValue,
  serverName: connection.value?.serverName,
  tokenEnvVar: connection.value?.tokenEnvVar,
  stdio: connection.value?.stdio,
})

const displayTabs = computed(() => buildAgentAccessSnippets(snippetOptions(displayToken.value)))
const currentTab = computed(() => displayTabs.value.find((tab) => tab.key === activeTab.value) || displayTabs.value[0] || null)

const errorStatus = (error) => Number(error?.status || error?.statusCode || error?.response?.status || 0)

const errorDetail = (error, fallback) => {
  const detail = error?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return detail.trim()
  if (detail && typeof detail === 'object') {
    const text = String(detail.message || detail.detail || '').trim()
    if (text) return text
  }
  return fallback
}

const accessRequest = (path, options = {}) => $fetch(`/access${path}`, { baseURL: apiBase, ...options })

const loadConnection = async () => {
  loading.value = true
  forbidden.value = false
  loadError.value = ''
  try {
    connection.value = await accessRequest('/connection')
  } catch (error) {
    if (errorStatus(error) === 403) forbidden.value = true
    else loadError.value = errorDetail(error, '读取连接信息失败')
  } finally {
    loading.value = false
  }
}

// The token is fetched only when it is actually needed (reveal or copy).
const ensureToken = async () => {
  if (token.value) return token.value
  tokenBusy.value = true
  tokenError.value = ''
  try {
    const res = await accessRequest('/token')
    token.value = String(res?.token || '').trim()
    if (!token.value) throw new Error('后端没有返回令牌')
    return token.value
  } catch (error) {
    tokenError.value = errorDetail(error, error?.message || '读取令牌失败')
    return ''
  } finally {
    tokenBusy.value = false
  }
}

const copyText = async (key, text) => {
  if (!process.client || typeof window === 'undefined') return
  const value = String(text || '')
  if (!value.trim()) return
  try {
    if (navigator?.clipboard?.writeText) {
      await navigator.clipboard.writeText(value)
    } else {
      const el = document.createElement('textarea')
      el.value = value
      el.setAttribute('readonly', '')
      el.style.position = 'fixed'
      el.style.left = '-9999px'
      document.body.appendChild(el)
      el.select()
      document.execCommand('copy')
      document.body.removeChild(el)
    }
    copiedKey.value = key
    if (copiedTimer) clearTimeout(copiedTimer)
    copiedTimer = setTimeout(() => {
      if (copiedKey.value === key) copiedKey.value = ''
    }, 1600)
  } catch {}
}

const toggleTokenReveal = async () => {
  if (tokenRevealed.value) {
    tokenRevealed.value = false
    return
  }
  if (await ensureToken()) tokenRevealed.value = true
}

const copyToken = async () => {
  const value = await ensureToken()
  if (value) await copyText('token', value)
}

const copySnippet = async (block) => {
  let text = block.text
  if (block.usesToken) {
    const value = await ensureToken()
    if (!value) return
    const tabs = buildAgentAccessSnippets(snippetOptions(value))
    text = tabs.flatMap((tab) => tab.blocks).find((item) => item.key === block.key)?.text || ''
  }
  await copyText(block.key, text)
}

const startRotate = () => {
  tokenMessage.value = ''
  tokenError.value = ''
  confirmingRotate.value = true
}

const rotateToken = async () => {
  rotating.value = true
  tokenError.value = ''
  try {
    const res = await accessRequest('/token/rotate', { method: 'POST' })
    token.value = String(res?.token || '').trim()
    confirmingRotate.value = false
    tokenMessage.value = '已生成新令牌。请把已配置的客户端换成新令牌。'
  } catch (error) {
    tokenError.value = errorDetail(error, '重新生成令牌失败')
    confirmingRotate.value = false
  } finally {
    rotating.value = false
  }
}

const saveHosts = async (hosts) => {
  hostsSaving.value = true
  hostsError.value = ''
  try {
    const res = await accessRequest('/mcp-hosts', { method: 'PUT', body: { hosts } })
    const saved = Array.isArray(res?.mcpAllowedHosts) ? res.mcpAllowedHosts : hosts
    connection.value = { ...(connection.value || {}), mcpAllowedHosts: saved }
    return true
  } catch (error) {
    hostsError.value = errorDetail(error, '保存失败')
    return false
  } finally {
    hostsSaving.value = false
  }
}

const addHosts = async () => {
  const additions = parseHostList(hostInput.value)
  if (!additions.length) return
  const next = parseHostList([...savedHosts.value, ...additions].join('\n'))
  if (await saveHosts(next)) hostInput.value = ''
}

const removeHost = (host) => saveHosts(savedHosts.value.filter((item) => item !== host))

const openDocs = async () => {
  const url = docsUrl.value
  if (!url || typeof window === 'undefined') return
  if (window.wechatDesktop?.openExternalUrl) {
    try {
      const result = await window.wechatDesktop.openExternalUrl(url)
      if (result?.ok !== false) return
    } catch {}
  }
  try { window.open(url, '_blank', 'noopener,noreferrer') } catch {}
}

onMounted(() => {
  void loadConnection()
})

onBeforeUnmount(() => {
  if (copiedTimer) clearTimeout(copiedTimer)
  copiedTimer = null
})
</script>

<style scoped>
.agent-access-focus:focus-visible {
  outline: 2px solid var(--app-accent);
  outline-offset: 2px;
}

.scrollbar-custom::-webkit-scrollbar {
  width: 6px;
  height: 6px;
}
.scrollbar-custom::-webkit-scrollbar-track {
  background: transparent;
}
.scrollbar-custom::-webkit-scrollbar-thumb {
  background: rgba(0, 0, 0, 0.12);
  border-radius: 8px;
}
</style>
