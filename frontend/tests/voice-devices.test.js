import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import VoiceTranscriptionSidebar from '~/components/chat/VoiceTranscriptionSidebar.vue'
import {
  normalizeVoiceDevice,
  voiceDeviceLabel,
  voiceGpuAvailable,
  voiceGpuDevice,
  voiceGpuDeviceNames,
  voiceGpuReason,
} from '~/lib/voice-devices'

const appleStatus = {
  cuda: { available: false, devices: [], reason: '未安装 CTranslate2 CUDA 运行依赖。' },
  appleGpu: { available: true, deviceCount: 1, devices: [{ name: 'Apple M4 Max' }], reason: '' },
}
const nvidiaStatus = {
  cuda: { available: true, devices: [{ name: 'RTX 4090' }], reason: '' },
  appleGpu: { available: false, devices: [], reason: '这台电脑不是 Apple 芯片的 Mac。' },
}

describe('voice inference devices', () => {
  it('keeps the Apple GPU as its own device and falls back to CPU for unknown values', () => {
    expect(normalizeVoiceDevice('metal')).toBe('metal')
    expect(normalizeVoiceDevice(' CUDA ')).toBe('cuda')
    expect(normalizeVoiceDevice('mps')).toBe('cpu')
    expect(normalizeVoiceDevice(undefined)).toBe('cpu')
    expect(voiceDeviceLabel('metal')).toBe('Apple GPU')
    expect(voiceDeviceLabel('cuda')).toBe('NVIDIA GPU')
    expect(voiceDeviceLabel('')).toBe('CPU')
  })

  it('offers the Apple GPU on Apple silicon and NVIDIA elsewhere', () => {
    expect(voiceGpuDevice(appleStatus)).toBe('metal')
    expect(voiceGpuDevice(nvidiaStatus)).toBe('cuda')
    expect(voiceGpuDevice({})).toBe('cuda')
    expect(voiceGpuAvailable(appleStatus, 'metal')).toBe(true)
    expect(voiceGpuAvailable(appleStatus, 'cuda')).toBe(false)
    expect(voiceGpuDeviceNames(appleStatus, 'metal')).toEqual(['Apple M4 Max'])
    expect(voiceGpuDeviceNames(nvidiaStatus, 'cuda')).toEqual(['RTX 4090'])
    expect(voiceGpuReason(nvidiaStatus, 'metal')).toContain('Apple')
  })

  it('both voice panels label the GPU option from the shared helper', () => {
    const settings = readFileSync(resolve(process.cwd(), 'components/SettingsDialog.vue'), 'utf8')
    const sidebar = readFileSync(resolve(process.cwd(), 'components/chat/VoiceTranscriptionSidebar.vue'), 'utf8')
    for (const source of [settings, sidebar]) {
      expect(source).toMatch(/from '~\/lib\/voice-devices'/)
      expect(source).toMatch(/labelForVoiceDevice\(voiceGpuDeviceId\)/)
      expect(source).not.toMatch(/=== 'cuda' \? 'cuda' : 'cpu'/)
    }
  })

  it('the chat sidebar offers and labels the Apple GPU for the Apple model', async () => {
    const setVoicePanelDevice = vi.fn()
    const state = {
      voiceSidebarOpen: ref(true),
      voiceTranscriptionStatus: ref({
        available: true, backend: 'mlx', model: 'qwen3-asr-17b-mlx-int8', modelReady: true,
        requestedDevice: 'metal', activeDevice: 'metal', supportedDevices: ['metal'], ...appleStatus,
        models: [{ id: 'qwen3-asr-17b-mlx-int8', name: 'Qwen3-ASR 1.7B · Apple GPU', downloaded: true, runtimeAvailable: true }],
      }),
      voiceTranscriptionStatusLoading: ref(false),
      nativeVoiceTranscriptionStatus: ref({ available: false, reason: '' }),
      nativeVoiceTranscriptionUnavailableReason: ref(''),
      voicePanelBusy: ref(false),
      voicePanelError: ref(''),
      voiceBatchConcurrency: ref(0),
      voiceBatchJob: ref({ status: 'idle', percent: 0 }),
      setVoicePanelDevice,
    }
    const wrapper = mount(VoiceTranscriptionSidebar, { props: { state } })
    const gpu = wrapper.get('.voice-device-cuda')
    expect(gpu.text()).toBe('Apple GPU')
    expect(gpu.attributes('aria-checked')).toBe('true')
    expect(wrapper.get('.voice-device-cpu').element.disabled).toBe(true)
    expect(wrapper.text()).toContain('Apple M4 Max')
    await gpu.trigger('click')
    expect(setVoicePanelDevice).toHaveBeenCalledWith('metal')
  })
})
