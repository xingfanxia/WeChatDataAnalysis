// fork: inference devices for voice transcription, including the Apple-silicon GPU (MLX / Metal).
// See docs/fork/voice-transcription.md.

export const VOICE_DEVICE_LABELS = Object.freeze({ cpu: 'CPU', cuda: 'NVIDIA GPU', metal: 'Apple GPU' })

export const normalizeVoiceDevice = (value) => {
  const device = String(value || '').trim().toLowerCase()
  return Object.prototype.hasOwnProperty.call(VOICE_DEVICE_LABELS, device) ? device : 'cpu'
}

export const voiceDeviceLabel = (value) => VOICE_DEVICE_LABELS[normalizeVoiceDevice(value)]

// On an Apple-silicon Mac the GPU choice is the Apple GPU; elsewhere it stays NVIDIA.
export const voiceGpuDevice = (status) => (status?.appleGpu?.available === true ? 'metal' : 'cuda')

// Name of the accelerator to show next to the active device, e.g. "Apple M4 Max".
export const voiceGpuDeviceNames = (status, device) => {
  const report = device === 'metal' ? status?.appleGpu : status?.cuda
  const devices = Array.isArray(report?.devices) ? report.devices : []
  return devices.map((item) => String(item?.name || '').trim()).filter(Boolean)
}

export const voiceGpuAvailable = (status, device) => {
  const report = device === 'metal' ? status?.appleGpu : status?.cuda
  return report?.available === true
}

export const voiceGpuReason = (status, device) => {
  const report = device === 'metal' ? status?.appleGpu : status?.cuda
  return String(report?.reason || '').trim()
}
