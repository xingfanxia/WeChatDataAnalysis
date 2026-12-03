// What ChatHistoryFloatingWindows.vue shows for one row of a forwarded history: the sender line, the time,
// then the branch for the row's renderType. Media rows show the media itself, so only their placeholder is
// kept. Shared by frontend/tests/chat-history-projection.test.js and the headless-Chromium check of the
// shared fixture (the backend's port is agent_api/render.py `window_presentation`).
import { formatChatHistoryVideoDuration, getChatHistoryPreviewLines } from '../lib/chat/chat-history'
import { formatFileSize, getVoiceDurationInSeconds } from '../lib/chat/formatters'

const MEDIA = { image: '[图片]', emoji: '[表情]', video: '[视频]', voice: '[语音]' }

export const shownRow = (info, rec) => {
  const out = { renderType: rec.renderType === 'quote' ? 'text' : rec.renderType, time: String(rec.fullTime || rec.sourcetime || '') }
  const sender = rec.senderDisplayName || rec.sourcename
  if (sender) out.sender = sender
  if (rec.renderType === 'file') {
    out.title = rec.title || rec.content || '文件'
    if (rec.fileSize) out.size = formatFileSize(rec.fileSize)
  } else if (rec.renderType === 'chatHistory') {
    out.title = rec.title || '聊天记录'
    out.text = getChatHistoryPreviewLines(rec).join('\n')
  } else if (rec.renderType === 'link') {
    out.title = rec.title || rec.content || rec.url || '链接'
    out.text = rec.content
  } else if (MEDIA[rec.renderType]) {
    out.text = MEDIA[rec.renderType]
    // The lengths exactly as the window prints them (MessageContent.vue: getVoiceDurationInSeconds(voiceDuration)";
    // ChatHistoryFloatingWindows.vue: v-if videoDuration, formatChatHistoryVideoDuration(videoDuration)).
    // The backend leaves out 0" and 0:00, which say nothing.
    if (rec.renderType === 'voice') {
      const seconds = getVoiceDurationInSeconds(rec.voiceDuration)
      if (seconds > 0) out.seconds = seconds
    } else if (rec.renderType === 'video' && rec.videoDuration) {
      const length = formatChatHistoryVideoDuration(rec.videoDuration)
      if (length !== '0:00') out.length = length
    }
  } else {
    out.text = rec.content
  }
  return out
}
