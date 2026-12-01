import { describe, it, expect } from 'vitest'
import { buildAgentAccessSnippets, maskAccessToken, parseHostList } from '../lib/api-settings.js'

const TOKEN = 'wda_TESTTOKEN0123456789abcdefghijklmnopqrstu'
const MCP_URL = 'http://127.0.0.1:10999/mcp'
const STDIO = { command: '/opt/example/bin/python3', args: ['-m', 'example.stdio'], available: true }

const allText = (tabs) => tabs.flatMap((tab) => tab.blocks.map((block) => block.text)).join('\n')
const blockText = (tabs, key) => tabs.flatMap((tab) => tab.blocks).find((block) => block.key === key)?.text

describe('maskAccessToken', () => {
  it('never contains the full token and shows at most a short prefix', () => {
    const masked = maskAccessToken(TOKEN)
    expect(masked).not.toContain(TOKEN)
    expect(masked.startsWith('wda_TE')).toBe(true)
    expect(masked).not.toContain(TOKEN.slice(0, 7))
  })

  it('hides short or empty tokens entirely', () => {
    expect(maskAccessToken('wda_short')).not.toMatch(/[a-z]/i)
    expect(maskAccessToken('')).toMatch(/^•+$/)
    expect(maskAccessToken(null)).toMatch(/^•+$/)
  })

  it('has the same length for tokens of different length', () => {
    expect(maskAccessToken(TOKEN).length).toBe(maskAccessToken(`${TOKEN}EXTRA`).length)
  })
})

describe('buildAgentAccessSnippets', () => {
  const tabs = buildAgentAccessSnippets({ mcpUrl: MCP_URL, token: TOKEN, serverName: 'wechat', tokenEnvVar: 'WECHAT_MCP_TOKEN', stdio: STDIO })

  it('builds the Claude Code command with URL and real token', () => {
    expect(blockText(tabs, 'claude-code-cli')).toBe(
      `claude mcp add --transport http wechat ${MCP_URL} --header "Authorization: Bearer ${TOKEN}"`,
    )
  })

  it('builds the Codex commands and config.toml block', () => {
    expect(blockText(tabs, 'codex-cli')).toBe(
      `export WECHAT_MCP_TOKEN=${TOKEN}\ncodex mcp add wechat --url ${MCP_URL} --bearer-token-env-var WECHAT_MCP_TOKEN`,
    )
    const toml = blockText(tabs, 'codex-toml')
    expect(toml).toBe(`[mcp_servers.wechat]\nurl = "${MCP_URL}"\nbearer_token_env_var = "WECHAT_MCP_TOKEN"`)
    expect(toml).not.toContain(TOKEN)
  })

  it('builds valid generic JSON with the bearer header', () => {
    const parsed = JSON.parse(blockText(tabs, 'json-http'))
    expect(parsed).toEqual({ mcpServers: { wechat: { url: MCP_URL, headers: { Authorization: `Bearer ${TOKEN}` } } } })
  })

  it('builds the stdio launch config without a token', () => {
    const parsed = JSON.parse(blockText(tabs, 'stdio-json'))
    expect(parsed).toEqual({ mcpServers: { wechat: { command: STDIO.command, args: STDIO.args } } })
    expect(blockText(tabs, 'stdio-json')).not.toContain(TOKEN)
  })

  it('omits the stdio tab when stdio is unavailable', () => {
    const keys = (stdio) => buildAgentAccessSnippets({ mcpUrl: MCP_URL, token: TOKEN, stdio }).map((tab) => tab.key)
    expect(keys({ ...STDIO, available: false })).not.toContain('stdio')
    expect(keys({ command: '', args: [], available: true })).not.toContain('stdio')
    expect(keys(undefined)).toEqual(['claude-code', 'codex', 'json'])
  })

  it('marks exactly the blocks that contain the token', () => {
    for (const block of tabs.flatMap((tab) => tab.blocks)) {
      expect(block.usesToken).toBe(block.text.includes(TOKEN))
    }
  })

  it('shows only the masked token when built for display', () => {
    const display = buildAgentAccessSnippets({ mcpUrl: MCP_URL, token: maskAccessToken(TOKEN), stdio: STDIO })
    const text = allText(display)
    expect(text).not.toContain(TOKEN)
    expect(text).toContain(MCP_URL)
  })

  it('falls back to default server name and env var', () => {
    const fallback = buildAgentAccessSnippets({ mcpUrl: MCP_URL, token: TOKEN, serverName: '', tokenEnvVar: '' })
    expect(blockText(fallback, 'codex-cli')).toContain('codex mcp add wechat --url')
    expect(blockText(fallback, 'codex-cli')).toContain('WECHAT_MCP_TOKEN')
  })
})

describe('parseHostList', () => {
  it('splits on whitespace and commas, trims and de-duplicates case-insensitively', () => {
    expect(parseHostList(' mac.example.ts.net, host.example.com:8443\nMAC.example.ts.net ，  ')).toEqual([
      'mac.example.ts.net',
      'host.example.com:8443',
    ])
    expect(parseHostList('')).toEqual([])
  })
})
