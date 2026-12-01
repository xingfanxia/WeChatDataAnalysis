export const API_BASE_OVERRIDE_KEY = 'ui.apiBaseOverride'

export const readApiBaseOverride = () => {
  if (!process.client) return ''
  try {
    const raw = localStorage.getItem(API_BASE_OVERRIDE_KEY)
    return String(raw || '').trim()
  } catch {
    return ''
  }
}

export const writeApiBaseOverride = (value) => {
  if (!process.client) return
  try {
    const v = String(value || '').trim()
    if (!v) localStorage.removeItem(API_BASE_OVERRIDE_KEY)
    else localStorage.setItem(API_BASE_OVERRIDE_KEY, v)
  } catch {}
}

export const normalizeApiBase = (value) => {
  const raw = String(value || '').trim()
  if (!raw) return '/api'

  let v = raw.replace(/\/$/, '')

  // If a full origin is provided, auto-append `/api` when missing.
  if (/^https?:\/\//i.test(v) && !/\/api$/i.test(v)) {
    v = `${v}/api`
  }

  return v.replace(/\/$/, '')
}

// ---------------------------------------------------------------------------
// Agent access (MCP) panel helpers (fork). Pure functions so they can be tested.

const ACCESS_TOKEN_MASK = '•'.repeat(12)
const ACCESS_TOKEN_VISIBLE_PREFIX = 6

// Shows a short prefix only for long tokens, so the visible part is always a
// small fraction of the secret; the mask length does not depend on the token.
export const maskAccessToken = (token) => {
  const value = String(token || '').trim()
  if (value.length < ACCESS_TOKEN_VISIBLE_PREFIX * 3) return ACCESS_TOKEN_MASK
  return `${value.slice(0, ACCESS_TOKEN_VISIBLE_PREFIX)}${ACCESS_TOKEN_MASK}`
}

// Splits free text (spaces, commas, new lines) into a de-duplicated host list.
export const parseHostList = (text) => {
  const seen = new Set()
  const hosts = []
  for (const part of String(text || '').split(/[\s,，;；]+/)) {
    const host = part.trim()
    const key = host.toLowerCase()
    if (!host || seen.has(key)) continue
    seen.add(key)
    hosts.push(host)
  }
  return hosts
}

/**
 * Client setup snippets for the MCP endpoint.
 * Returns tabs: [{ key, label, hint, blocks: [{ key, label, usesToken, text }] }].
 * Pass the masked token for display and the real token for copying.
 */
export const buildAgentAccessSnippets = ({
  mcpUrl,
  token,
  serverName = 'wechat',
  tokenEnvVar = 'WECHAT_MCP_TOKEN',
  stdio = null,
} = {}) => {
  const url = String(mcpUrl || '').trim()
  const secret = String(token || '').trim()
  const name = String(serverName || '').trim() || 'wechat'
  const envVar = String(tokenEnvVar || '').trim() || 'WECHAT_MCP_TOKEN'
  const authHeader = `Bearer ${secret}`

  const tabs = [
    {
      key: 'claude-code',
      label: 'Claude Code',
      hint: '在终端运行，添加后在 Claude Code 里用 /mcp 查看连接状态。',
      blocks: [
        {
          key: 'claude-code-cli',
          usesToken: true,
          label: '命令行',
          text: `claude mcp add --transport http ${name} ${url} --header "Authorization: ${authHeader}"`,
        },
      ],
    },
    {
      key: 'codex',
      label: 'Codex',
      hint: '令牌放在环境变量里，Codex 启动时读取。也可以直接写配置文件。',
      blocks: [
        {
          key: 'codex-cli',
          usesToken: true,
          label: '命令行',
          text: `export ${envVar}=${secret}\ncodex mcp add ${name} --url ${url} --bearer-token-env-var ${envVar}`,
        },
        {
          key: 'codex-toml',
          usesToken: false,
          label: '~/.codex/config.toml',
          text: `[mcp_servers.${name}]\nurl = ${JSON.stringify(url)}\nbearer_token_env_var = ${JSON.stringify(envVar)}`,
        },
      ],
    },
    {
      key: 'json',
      label: '通用 JSON',
      hint: 'Cursor 等支持 HTTP 的 MCP 客户端，写进它们的 MCP 配置文件。',
      blocks: [
        {
          key: 'json-http',
          usesToken: true,
          label: 'mcpServers',
          text: JSON.stringify({ mcpServers: { [name]: { url, headers: { Authorization: authHeader } } } }, null, 2),
        },
      ],
    },
  ]

  const command = String(stdio?.command || '').trim()
  if (stdio?.available && command) {
    const args = Array.isArray(stdio.args) ? stdio.args.map((arg) => String(arg)) : []
    tabs.push({
      key: 'stdio',
      label: '命令行启动',
      hint: '由客户端在本机启动进程，直接读取本机数据文件，不需要令牌，只能在这台电脑上用。',
      blocks: [
        {
          key: 'stdio-json',
          usesToken: false,
          label: 'mcpServers',
          text: JSON.stringify({ mcpServers: { [name]: { command, args } } }, null, 2),
        },
      ],
    })
  }

  return tabs
}

