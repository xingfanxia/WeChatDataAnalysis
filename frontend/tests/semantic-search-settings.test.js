import { describe, expect, it } from 'vitest'
import { describeSemanticStatus, downloadSourceLabel, formatBytes, formatEta } from '~/lib/semantic-search'

const readyIndex = {
  exists: true,
  ready: true,
  generation: 7,
  modelMatches: true,
  publishedAt: 1_700_000_000,
  publishedChunks: 384850,
  publishedChats: 2483,
  diskBytes: 1059363680,
}
const downloadedModel = { downloaded: true, loaded: false, idleUnloadSeconds: 600, downloadSource: 'huggingface', download: { status: 'ready' } }

describe('semantic search settings view model', () => {
  it('first use: model missing, nothing else possible', () => {
    const view = describeSemanticStatus({ model: { downloaded: false, download: { status: 'idle' } }, index: { exists: false }, build: { status: 'idle' } })
    expect(view.model.state).toBe('missing')
    expect(view.canDownload).toBe(true)
    expect(view.canBuild).toBe(false)
    expect(view.canDelete).toBe(false)
    expect(view.index.label).toBe('未构建')
    expect(view.polling).toBe(false)
  })

  it('download in progress shows bytes and percent and polls', () => {
    const view = describeSemanticStatus({
      model: { downloaded: false, download: { status: 'downloading', downloadedBytes: 82231864, totalBytes: 164463728 } },
      index: { exists: false },
      build: { status: 'idle' },
    })
    expect(view.model.state).toBe('downloading')
    expect(view.model.percent).toBe(50)
    expect(view.model.detail).toBe('78.4 MB / 157 MB')
    expect(view.polling).toBe(true)
    expect(view.canDownload).toBe(false)
  })

  it('model ready without an index offers the first build', () => {
    const view = describeSemanticStatus({ model: downloadedModel, index: { exists: false }, build: { status: 'idle' } })
    expect(view.canBuild).toBe(true)
    expect(view.buildLabel).toBe('开始构建')
    expect(view.rebuild).toBe(false)
  })

  it('building shows phase, chats, chunks, ETA and allows only cancel', () => {
    const view = describeSemanticStatus({
      model: downloadedModel,
      index: readyIndex,
      build: { status: 'building', phase: 'indexing', chatsDone: 500, chatsToIndex: 2000, chunksEmbedded: 120000, etaSeconds: 1800 },
    })
    expect(view.index.state).toBe('building')
    expect(view.index.percent).toBe(25)
    expect(view.index.detail).toBe('500 / 2,000 个会话 · 已处理 120,000 个片段 · 剩余约 30 分钟')
    expect(view.canCancel).toBe(true)
    expect(view.canBuild).toBe(false)
    expect(view.canDelete).toBe(false)
    expect(view.polling).toBe(true)
  })

  it('background updates are labelled as such', () => {
    const view = describeSemanticStatus({
      model: downloadedModel,
      index: readyIndex,
      build: { status: 'building', phase: 'listing', options: { auto: true } },
    })
    expect(view.index.label).toBe('后台更新中')
    expect(view.index.percent).toBe(null)
  })

  it('ready index shows counts, size and update time', () => {
    const view = describeSemanticStatus({
      model: { ...downloadedModel, loaded: true },
      index: readyIndex,
      build: { status: 'ready' },
      autoUpdate: { enabled: true, minIntervalSeconds: 300 },
    })
    expect(view.model.label).toBe('已下载 · 已载入内存')
    expect(view.index.state).toBe('ready')
    expect(view.index.detail).toMatch(/^2,483 个会话 · 384,850 个片段 · 0\.99 GB · 更新于 \d{4}-\d{2}-\d{2} \d{2}:\d{2}$/)
    expect(view.buildLabel).toBe('立即更新')
    expect(view.canDelete).toBe(true)
    expect(view.autoUpdateText).toContain('最多每 5 分钟一次')
    expect(view.idleMinutes).toBe(10)
  })

  it('an index from another model needs a rebuild', () => {
    const view = describeSemanticStatus({ model: downloadedModel, index: { ...readyIndex, modelMatches: false }, build: { status: 'idle' } })
    expect(view.index.state).toBe('outdated')
    expect(view.buildLabel).toBe('重新构建')
    expect(view.rebuild).toBe(true)
  })

  it('errors and a busy lock surface as messages', () => {
    expect(describeSemanticStatus({ model: downloadedModel, index: readyIndex, build: { status: 'error', error: 'OperationalError: x' } }).index.error).toBe('OperationalError: x')
    expect(describeSemanticStatus({ model: downloadedModel, index: readyIndex, build: { status: 'busy' } }).index.error).toContain('另一个后端')
    const failed = describeSemanticStatus({ model: { downloaded: false, download: { status: 'error', error: 'timeout' } }, index: { exists: false } })
    expect(failed.model.state).toBe('error')
    expect(failed.canDownload).toBe(true)
  })

  it('model line and cost chips follow the runtime; CPU on a Mac without the GPU extra says how to switch', () => {
    const gpu = describeSemanticStatus({ model: { ...downloadedModel, runtime: 'gpu', sizeMb: 2290, selection: { gpuAvailable: true } } })
    expect(gpu.runtime.label).toBe('Apple GPU')
    expect(gpu.runtime.size).toBe('约 2.3 GB')
    expect(gpu.runtime.chips.join(' ')).toContain('GPU')
    expect(gpu.runtime.hint).toBe('')

    const command = 'uv sync --no-editable --extra voice-transcription --extra voice-transcription-apple --extra semantic-search-gpu'
    const cpu = describeSemanticStatus({ model: { ...downloadedModel, runtime: 'cpu', sizeMb: 164, selection: { gpuAvailable: false, gpuInstallCommand: command } } })
    expect(cpu.runtime.label).toBe('CPU')
    expect(cpu.runtime.size).toBe('约 164 MB')
    expect(cpu.runtime.chips[0]).toContain('CPU')
    expect(cpu.runtime.hint).toContain(command)

    // Packaged app or non-Apple machine: no install hint.
    expect(describeSemanticStatus({ model: { ...downloadedModel, runtime: 'cpu', selection: { gpuAvailable: false } } }).runtime.hint).toBe('')
  })

  it('formats', () => {
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(1536)).toBe('1.5 KB')
    expect(formatEta(30)).toBe('不到 1 分钟')
    expect(formatEta(3900)).toBe('约 1 小时 5 分钟')
    expect(downloadSourceLabel('hf-mirror')).toBe('hf-mirror 镜像')
    expect(downloadSourceLabel('huggingface')).toBe('Hugging Face 官方')
  })
})
