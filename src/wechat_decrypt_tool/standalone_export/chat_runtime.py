"""Fork: viewer runtime for chat HTML exports written in standalone mode.

Written for the fork against the open markup in `chat_export_service.py`
(`#wcePageMeta`, `#wceMediaIndex`, `data-render-type`, `data-wce-*` hooks). It
does no integrity checking. Older pages are stored as `pages/page-NNNN.js`
files produced by `page_fragment_js()` and loaded on demand through `<script>`
tags, which also works when the export is opened from `file://`.
"""

from __future__ import annotations

import json

PAGE_REGISTRY = "__WCE_FORK_PAGES__"


def page_fragment_js(page_no: int, fragment_html: str) -> str:
    """One older page of a paged chat export, in the fork runtime's format."""
    payload = (
        json.dumps(str(fragment_html or ""), ensure_ascii=False)
        .replace("</", "<\\/")
        .replace(" ", "\\u2028")
        .replace(" ", "\\u2029")
    )
    return f"(window.{PAGE_REGISTRY}=window.{PAGE_REGISTRY}||{{}})[{int(page_no)}]={payload};\n"


CHAT_RUNTIME_JS = r"""/* WeChatDataAnalysis fork: offline chat export viewer (standalone mode, unsealed). */
(function () {
  'use strict'
  var PAGE_REGISTRY = '__WCE_FORK_PAGES__'
  var doc = document
  var byId = function (id) { return doc.getElementById(id) }
  var runtimeSrc = (function () {
    try {
      if (doc.currentScript && doc.currentScript.src) return String(doc.currentScript.src)
      var scripts = doc.querySelectorAll('script[src]')
      for (var i = 0; i < scripts.length; i++) {
        if (/(^|\/)chat-export\.js(?:[?#].*)?$/.test(scripts[i].src)) return String(scripts[i].src)
      }
    } catch (e) {}
    return ''
  })()

  function readJson(id) {
    var el = byId(id)
    if (!el) return null
    try { return JSON.parse(el.textContent || 'null') } catch (e) { return null }
  }

  function messageWrappers() {
    var list = byId('wceMessageList')
    return list ? Array.prototype.slice.call(list.querySelectorAll('[data-render-type]')) : []
  }

  function setText(id, text) {
    var el = byId(id)
    if (el) el.textContent = text || ''
  }

  // ---- paging -------------------------------------------------------------
  var pageMeta = readJson('wcePageMeta')
  var totalPages = pageMeta && pageMeta.totalPages ? Number(pageMeta.totalPages) : 1
  var loadedFrom = pageMeta && pageMeta.initialPage ? Number(pageMeta.initialPage) : totalPages
  var loadingPage = null

  function pageSrc(n) {
    var pad = String(n)
    var width = Number((pageMeta && pageMeta.padWidth) || 4)
    while (pad.length < width) pad = '0' + pad
    return String((pageMeta && pageMeta.pageFilePrefix) || 'pages/page-') + pad + String((pageMeta && pageMeta.pageFileSuffix) || '.js')
  }

  function updatePager() {
    var pager = byId('wcePager')
    if (!pager) return
    var remaining = loadedFrom - 1
    pager.style.display = remaining > 0 ? '' : 'none'
    var btn = byId('wceLoadPrevBtn')
    if (btn) btn.disabled = !!loadingPage
    setText('wceLoadPrevStatus', remaining > 0 ? ('已显示 ' + (totalPages - remaining) + '/' + totalPages + ' 页') : '')
  }

  function insertPage(n, html) {
    var list = byId('wceMessageList')
    var container = byId('messageContainer')
    if (!list) return
    var before = container ? container.scrollHeight : 0
    var holder = doc.createElement('div')
    holder.innerHTML = String(html || '')
    var frag = doc.createDocumentFragment()
    while (holder.firstChild) frag.appendChild(holder.firstChild)
    list.insertBefore(frag, list.firstChild)
    if (container) container.scrollTop += container.scrollHeight - before
    applyFilter()
  }

  function loadPreviousPage() {
    if (loadingPage) return loadingPage
    var n = loadedFrom - 1
    if (n < 1) return Promise.resolve(false)
    var registry = window[PAGE_REGISTRY] = window[PAGE_REGISTRY] || {}
    loadingPage = new Promise(function (resolve) {
      var finish = function (ok) {
        if (ok && typeof registry[n] === 'string') {
          insertPage(n, registry[n])
          delete registry[n]
          loadedFrom = n
        } else {
          setText('wceLoadPrevStatus', '第 ' + n + ' 页加载失败，请确认 pages/ 目录完整')
        }
        loadingPage = null
        updatePager()
        resolve(!!ok)
      }
      if (typeof registry[n] === 'string') { finish(true); return }
      var s = doc.createElement('script')
      s.src = pageSrc(n)
      s.onload = function () { finish(typeof registry[n] === 'string') }
      s.onerror = function () { finish(false) }
      doc.head.appendChild(s)
    })
    updatePager()
    return loadingPage
  }

  function loadAllPages() {
    if (loadedFrom <= 1) return Promise.resolve(true)
    return loadPreviousPage().then(function (ok) { return ok ? loadAllPages() : false })
  }

  // ---- message type filter ------------------------------------------------
  function applyFilter() {
    var select = byId('messageTypeFilter')
    var value = select ? String(select.value || 'all') : 'all'
    messageWrappers().forEach(function (el) {
      var type = el.getAttribute('data-render-type') || ''
      if (value === 'all' || type === value) el.removeAttribute('data-wcef-hidden')
      else el.setAttribute('data-wcef-hidden', '1')
    })
    var dividers = doc.querySelectorAll('#wceMessageList [data-wce-time-divider]')
    for (var i = 0; i < dividers.length; i++) {
      if (value === 'all') dividers[i].removeAttribute('data-wcef-hidden')
      else dividers[i].setAttribute('data-wcef-hidden', '1')
    }
  }

  // ---- message search -----------------------------------------------------
  var hits = []
  var hitIndex = -1
  var lastQuery = ''

  function clearHits() {
    hits.forEach(function (el) { el.classList.remove('wcef-hit', 'wcef-hit-current') })
    hits = []
    hitIndex = -1
  }

  function focusHit(i) {
    if (!hits.length) return
    hitIndex = (i + hits.length) % hits.length
    hits.forEach(function (el) { el.classList.remove('wcef-hit-current') })
    var el = hits[hitIndex]
    el.classList.add('wcef-hit-current')
    try { el.scrollIntoView({ block: 'center' }) } catch (e) { el.scrollIntoView() }
    setText('wceMessageSearchStatus', (hitIndex + 1) + '/' + hits.length)
  }

  function runSearch() {
    var input = byId('wceMessageSearchInput')
    var query = input ? String(input.value || '').trim().toLowerCase() : ''
    if (!query) { clearHits(); lastQuery = ''; setText('wceMessageSearchStatus', ''); return }
    if (query === lastQuery && hits.length) { focusHit(hitIndex + 1); return }
    setText('wceMessageSearchStatus', loadedFrom > 1 ? '加载全部分页…' : '')
    loadAllPages().then(function () {
      clearHits()
      lastQuery = query
      hits = messageWrappers().filter(function (el) {
        return !el.hasAttribute('data-wcef-hidden') && String(el.textContent || '').toLowerCase().indexOf(query) >= 0
      })
      hits.forEach(function (el) { el.classList.add('wcef-hit') })
      if (hits.length) focusHit(hits.length - 1)
      else setText('wceMessageSearchStatus', '无结果')
    })
  }

  // ---- date jump ----------------------------------------------------------
  function jumpToDate() {
    var input = byId('wceDateJumpInput')
    var value = input ? String(input.value || '').trim() : ''
    if (!value) { setText('wceDateJumpStatus', '请选择日期'); return }
    setText('wceDateJumpStatus', loadedFrom > 1 ? '加载全部分页…' : '')
    loadAllPages().then(function () {
      var target = null
      var all = messageWrappers()
      for (var i = 0; i < all.length; i++) {
        var d = all[i].getAttribute('data-wce-date') || ''
        if (d && d >= value && !all[i].hasAttribute('data-wcef-hidden')) { target = all[i]; break }
      }
      if (!target) { setText('wceDateJumpStatus', '该日期及之后没有消息'); return }
      try { target.scrollIntoView({ block: 'start' }) } catch (e) { target.scrollIntoView() }
      var got = target.getAttribute('data-wce-date') || ''
      setText('wceDateJumpStatus', got === value ? '' : ('最近的消息在 ' + got))
    })
  }

  // ---- session list -------------------------------------------------------
  function exportRoot() {
    try { return runtimeSrc ? new URL('../', runtimeSrc) : null } catch (e) { return null }
  }

  function syncFolderSessions() {
    var catalog = window.__WCE_FOLDER_SESSIONS__
    var container = doc.querySelector('[data-wce-session-list="1"]')
    var root = exportRoot()
    if (!catalog || !Array.isArray(catalog.items) || !container || !root) return
    var current = ''
    try { current = decodeURIComponent(location.pathname || '').replace(/\\/g, '/') } catch (e) { current = String(location.pathname || '') }
    var frag = doc.createDocumentFragment()
    catalog.items.forEach(function (item) {
      var convDir = String((item && item.convDir) || '').replace(/\\/g, '/').replace(/^\/+|\/+$/g, '')
      if (!convDir) return
      var name = String((item && item.displayName) || '').trim() || '会话'
      var active = current.slice(-('/' + convDir + '/messages.html').length) === '/' + convDir + '/messages.html'
      var a = doc.createElement('a')
      a.href = new URL(convDir + '/messages.html', root).href
      a.className = 'px-3 cursor-pointer transition-colors duration-150 border-b border-gray-100 h-[calc(80px/var(--dpr))] flex items-center ' + (active ? 'bg-[#DEDEDE]' : 'hover:bg-[#F5F5F5]')
      a.setAttribute('data-wce-session-item', '1')
      a.setAttribute('data-wce-session-name', name)
      a.setAttribute('data-wce-session-username', String((item && item.username) || ''))
      if (active) a.setAttribute('aria-current', 'page')
      var box = doc.createElement('div')
      box.className = 'w-[calc(45px/var(--dpr))] h-[calc(45px/var(--dpr))] rounded-md overflow-hidden bg-gray-300 flex-shrink-0'
      var avatar = String((item && item.avatarPath) || '').replace(/^\/+/, '')
      if (avatar) {
        var img = doc.createElement('img')
        img.src = new URL(avatar, root).href
        img.alt = ''
        img.className = 'w-full h-full object-cover'
        box.appendChild(img)
      } else {
        var fb = doc.createElement('div')
        fb.className = 'w-full h-full flex items-center justify-center text-white text-xs font-bold'
        fb.style.backgroundColor = '#4B5563'
        fb.textContent = name.slice(0, 1) || '?'
        box.appendChild(fb)
      }
      a.appendChild(box)
      var body = doc.createElement('div')
      body.className = 'flex-1 min-w-0 ml-3'
      var head = doc.createElement('div')
      head.className = 'flex items-center justify-between'
      var title = doc.createElement('h3')
      title.className = 'text-sm font-medium text-gray-900 truncate'
      title.textContent = name
      var time = doc.createElement('span')
      time.className = 'text-xs text-gray-500 flex-shrink-0 ml-2'
      time.textContent = String((item && item.lastTimeText) || '')
      head.appendChild(title)
      head.appendChild(time)
      var preview = doc.createElement('p')
      preview.className = 'text-xs text-gray-500 truncate mt-0.5 leading-tight'
      preview.textContent = String((item && item.previewText) || '')
      body.appendChild(head)
      body.appendChild(preview)
      a.appendChild(body)
      frag.appendChild(a)
    })
    container.replaceChildren(frag)
  }

  function filterSessions() {
    var input = byId('sessionSearchInput')
    var clear = byId('sessionSearchClear')
    var q = input ? String(input.value || '').trim().toLowerCase() : ''
    if (clear) clear.style.display = q ? '' : 'none'
    var items = doc.querySelectorAll('[data-wce-session-item]')
    for (var i = 0; i < items.length; i++) {
      var hay = ((items[i].getAttribute('data-wce-session-name') || '') + ' ' + (items[i].getAttribute('data-wce-session-username') || '')).toLowerCase()
      if (!q || hay.indexOf(q) >= 0) items[i].removeAttribute('data-wcef-hidden')
      else items[i].setAttribute('data-wcef-hidden', '1')
    }
  }

  // ---- voice --------------------------------------------------------------
  var playing = null

  function stopPlaying() {
    if (!playing) return
    try { playing.audio.pause(); playing.audio.currentTime = 0 } catch (e) {}
    if (playing.el) playing.el.classList.remove('wcef-playing')
    playing = null
  }

  function toggleAudio(audio, el) {
    if (!audio) return
    if (playing && playing.audio === audio) { stopPlaying(); return }
    stopPlaying()
    playing = { audio: audio, el: el }
    if (el) el.classList.add('wcef-playing')
    audio.onended = stopPlaying
    var p = audio.play()
    if (p && typeof p.catch === 'function') p.catch(function () { stopPlaying() })
  }

  // ---- merged chat records (chatHistory) ----------------------------------
  var mediaIndex = readJson('wceMediaIndex') || {}

  function mediaLookup(kinds, keys) {
    for (var i = 0; i < kinds.length; i++) {
      var map = mediaIndex[kinds[i]] || {}
      for (var j = 0; j < keys.length; j++) {
        var k = String(keys[j] || '').trim().toLowerCase()
        if (k && map[k]) return String(map[k])
      }
    }
    return ''
  }

  function decodeB64Utf8(b64) {
    try {
      var bin = atob(String(b64 || ''))
      var bytes = new Uint8Array(bin.length)
      for (var i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i)
      return new TextDecoder('utf-8').decode(bytes)
    } catch (e) { return '' }
  }

  // A port of the chat window's parseChatHistoryRecord (frontend/lib/chat/chat-history.js): the same
  // normalisation, item list, fields, renderType, title and content, so an export lists what the window lists
  // (checked against the window's shared fixture by frontend/tests/export-viewer-record.test.js).
  function replaceInvalidCharRef(match, hex, dec) {
    var digits = String(hex !== undefined ? hex : dec).replace(/^0+/, '') || '0'
    if (digits.length > 8) return '�'
    var code = parseInt(digits, hex !== undefined ? 16 : 10)
    var allowed = code === 0x9 || code === 0xA || code === 0xD || (code >= 0x20 && code <= 0xD7FF)
      || (code >= 0xE000 && code <= 0xFFFD) || (code >= 0x10000 && code <= 0x10FFFF)
    return allowed ? match : '�'
  }

  function toArray(list) { return Array.prototype.slice.call(list || []) }
  function sameTag(node, tag) { return String((node && node.tagName) || '').toLowerCase() === String(tag || '').toLowerCase() }
  function oneLineUrl(value) { return String(value || '').trim().replace(/\s+/g, '') }
  function isMd5(value) { return /^[0-9a-f]{32}$/i.test(String(value || '').trim()) }
  function stripInvisible(value) { return String(value || '').replace(/[ㅤ⠀]/g, '').trim() }

  function firstByTag(node, tag) {
    var els = toArray(node.getElementsByTagName(tag))
    for (var i = 0; i < els.length; i++) if (els[i] && els[i].parentNode === node) return els[i]
    return els[0] || null
  }

  function getText(node, tag) {
    try { var target = node ? firstByTag(node, tag) : null; return String((target && target.textContent) || '').trim() } catch (e) { return '' }
  }

  function xmlOf(target) {
    var raw = String(target.textContent || '').trim()
    if (raw && raw.charAt(0) === '<' && raw.charAt(raw.length - 1) === '>') return raw
    if (typeof XMLSerializer !== 'undefined') return new XMLSerializer().serializeToString(target)
    return ''
  }

  function getAnyXml(node, tag) {
    try { var target = node ? firstByTag(node, tag) : null; return target ? xmlOf(target) : '' } catch (e) { return '' }
  }

  function getDirectChildXml(node, tag) {
    try {
      var children = toArray(node && node.children)
      for (var i = 0; i < children.length; i++) if (sameTag(children[i], tag)) return xmlOf(children[i])
    } catch (e) {}
    return ''
  }

  function closestByTag(node, tag) {
    var lower = String(tag || '').toLowerCase()
    for (var cur = node; cur; cur = cur.parentNode) {
      if (cur.nodeType === 1 && String(cur.tagName || '').toLowerCase() === lower) return cur
    }
    return null
  }

  var IMAGE_FMTS = ['jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp', 'heic', 'heif']
  var AUDIO_FMTS = ['silk', 'amr', 'aud', 'mp3', 'wav', 'm4a', 'aac', 'ogg', 'opus']
  var VIDEO_FMTS = ['mp4', 'mov', 'm4v', 'avi', 'mkv', 'webm']

  function recordItem(node, idx) {
    var datatype = String(node.getAttribute('datatype') || getText(node, 'datatype') || '').trim()
    var datatitle = getText(node, 'datatitle')
    var datadesc = getText(node, 'datadesc')
    var link = oneLineUrl(getText(node, 'link') || getText(node, 'dataurl') || getText(node, 'url'))
    var fullmd5 = getText(node, 'fullmd5')
    var md5 = getText(node, 'md5') || getText(node, 'emoticonmd5') || getText(node, 'emojiMd5')
    var nested = getAnyXml(node, 'recordxml') || getDirectChildXml(node, 'recordxml')
      || getAnyXml(node, 'recorditem') || getDirectChildXml(node, 'recorditem')
      || getText(node, 'recordxml') || getText(node, 'recorditem')
    var content = datatitle || datadesc
    if (!content) {
      if (datatype === '4') content = '[视频]'
      else if (datatype === '2' || datatype === '3') content = '[图片]'
      else if (datatype === '47' || datatype === '37') content = '[表情]'
      else if (datatype) content = '[消息 ' + datatype + ']'
      else content = '[消息]'
    }
    var fmt = getText(node, 'datafmt').trim().toLowerCase().replace(/^\./, '')
    var renderType = 'text'
    if (datatype === '17') renderType = 'chatHistory'
    else if (datatype === '8') renderType = 'file'  // a file is a file card, whatever its format, checksum or URL says
    else if (datatype === '5' || link) renderType = 'link'
    else if (datatype === '4' || VIDEO_FMTS.indexOf(fmt) >= 0) renderType = 'video'
    else if (datatype === '3' || AUDIO_FMTS.indexOf(fmt) >= 0) renderType = 'voice'
    else if (datatype === '47' || datatype === '37') renderType = 'emoji'
    else if (datatype === '2' || datatype === '3' || IMAGE_FMTS.indexOf(fmt) >= 0 || (datatype !== '1' && isMd5(fullmd5))) renderType = 'image'
    else if (isMd5(md5) && /表情/.test(String(content || ''))) renderType = 'emoji'
    var title = ''
    var url = ''
    var record = ''
    if (renderType === 'chatHistory') {
      title = datatitle || content || '聊天记录'
      content = datadesc || ''
      record = nested
    } else if (renderType === 'link') {
      title = datatitle || content || ''
      url = link || oneLineUrl(getText(node, 'externurl'))
      var cleanDesc = stripInvisible(datadesc)
      var cleanTitle = stripInvisible(title)
      content = (!cleanDesc || (cleanTitle && cleanDesc === cleanTitle)) ? '' : String(datadesc || '').trim()
    } else if (renderType === 'file') {
      title = datatitle
    }
    return {
      index: idx, datatype: datatype, renderType: renderType, name: getText(node, 'sourcename'),
      time: getText(node, 'sourcetime'), title: title, content: content, url: url, record: record,
      duration: getText(node, 'duration'), datasize: getText(node, 'datasize'), fullmd5: fullmd5,
      thumbmd5: getText(node, 'thumbfullmd5'), md5: md5, serverId: getText(node, 'fromnewmsgid'),
    }
  }

  function parseRecord(xml) {
    var text = String(xml || '').trim()
    if (!text) return []
    text = text
      .replace(/&#x20;/g, ' ')
      .replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, '')
      .replace(/&#(?:x([0-9a-fA-F]+)|([0-9]+));/g, replaceInvalidCharRef)
      .replace(/&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[\da-fA-F]+;)/g, '&amp;')
    var parsed
    try { parsed = new DOMParser().parseFromString(text, 'text/xml') } catch (e) { return [] }
    if (!parsed || parsed.getElementsByTagName('parsererror').length) return []
    var root = parsed.documentElement
    var lists = toArray(parsed.getElementsByTagName('datalist'))
    var list = null
    for (var i = 0; i < lists.length && root; i++) if (closestByTag(lists[i], 'recorditem') === root) { list = lists[i]; break }
    list = list || lists[0] || null
    var holder = list || root
    var nodes = toArray(holder && holder.children).filter(function (n) { return sameTag(n, 'dataitem') })
    return nodes.map(recordItem)
  }

  // The window's formatters (frontend/lib/chat/formatters.js, chat-history.js).
  function fileSizeText(datasize) {
    var text = String(datasize || '').trim()
    if (!/^[0-9]{1,15}$/.test(text) || Number(text) <= 0) return ''
    var value = parseFloat(text)
    if (value < 1024) return value + ' B'
    if (value < 1024 * 1024) return (value / 1024).toFixed(2) + ' KB'
    return (value / 1024 / 1024).toFixed(2) + ' MB'
  }

  function voiceSeconds(duration) {
    var value = Number(duration || 0)
    if (!isFinite(value) || value <= 0) return 0
    return Math.max(1, Math.round(value / 1000))
  }

  function videoLength(duration) {
    var text = String(duration || '').trim()
    if (!text) return ''
    var total = Math.max(0, parseInt(text, 10) || 0)
    if (!total) return ''  // 0:00 says nothing
    var minutes = Math.floor(total / 60)
    var seconds = total % 60
    return minutes <= 0 ? ('0:' + (seconds < 10 ? '0' : '') + seconds) : (minutes + ':' + (seconds < 10 ? '0' : '') + seconds)
  }

  function previewLines(text) {
    var raw = String(text || '').trim()
    if (!raw) return []
    return raw.split(/\r?\n/).map(function (s) { return s.trim() }).filter(Boolean).slice(0, 4)
  }

  function el(tag, cls, text) {
    var e = doc.createElement(tag)
    if (cls) e.className = cls
    if (text != null) e.textContent = text
    return e
  }

  function renderRecordBody(item, openNested) {
    var body = el('div', 'wcef-rec-body')
    var t = item.renderType
    var serverMd5 = ((mediaIndex.serverMd5 || {})[item.serverId] || '')
    var keys = [item.fullmd5, item.thumbmd5, item.md5, serverMd5]
    if (t === 'chatHistory') {
      var title = item.title || '聊天记录'
      var b = el('button', 'wcef-rec-nested', null)
      b.type = 'button'
      b.appendChild(el('span', 'wcef-rec-title', title))
      var lines = previewLines(item.content)
      if (lines.length) b.appendChild(el('small', 'wcef-rec-text', lines.join('\n')))
      b.addEventListener('click', function () { openNested(title, item.record) })
      body.appendChild(b)
      return body
    }
    if (t === 'file') {
      var card = el('div', 'wcef-rec-file', null)
      card.appendChild(el('span', 'wcef-rec-title', item.title || item.content || '文件'))
      var size = fileSizeText(item.datasize)
      if (size) card.appendChild(el('small', 'wcef-rec-size', size))
      body.appendChild(card)
      return body
    }
    if (t === 'link') {
      var a = el('a', 'wcef-rec-link', null)
      a.appendChild(el('span', 'wcef-rec-title', item.title || item.content || item.url || '链接'))
      if (/^https?:\/\//i.test(item.url)) { a.href = item.url; a.target = '_blank'; a.rel = 'noreferrer noopener' }
      if (item.content) a.appendChild(el('small', 'wcef-rec-text', item.content))
      body.appendChild(a)
      return body
    }
    if (t === 'video') {
      var video = mediaLookup(['videos'], keys)
      var poster = mediaLookup(['videoThumbs', 'images'], keys)
      if (video) {
        var v = doc.createElement('video')
        v.src = video; v.controls = true; v.preload = 'metadata'
        if (poster) v.poster = poster
        body.appendChild(v)
      } else if (poster) {
        var vi = doc.createElement('img'); vi.src = poster; vi.alt = '视频'; body.appendChild(vi)
        body.appendChild(el('small', '', '视频文件未导出'))
      } else body.appendChild(el('span', 'wcef-media-missing', '[视频] 未导出'))
      var length = videoLength(item.duration)
      if (length) body.appendChild(el('span', 'wcef-rec-length', length))
      return body
    }
    if (t === 'emoji') {
      var emoji = mediaLookup(['emojis', 'images'], keys)
      if (emoji) { var ei = doc.createElement('img'); ei.src = emoji; ei.alt = '表情'; body.appendChild(ei) }
      else body.appendChild(el('span', 'wcef-media-missing', '[表情] 未导出'))
      return body
    }
    if (t === 'image') {
      var image = mediaLookup(['images', 'videoThumbs', 'emojis'], keys)
      if (image) {
        var ia = doc.createElement('a'); ia.href = image; ia.target = '_blank'; ia.rel = 'noreferrer noopener'
        var ii = doc.createElement('img'); ii.src = image; ii.alt = '图片'; ia.appendChild(ii); body.appendChild(ia)
      } else body.appendChild(el('span', 'wcef-media-missing', '[图片] 未导出'))
      return body
    }
    if (t === 'voice') {
      var secs = voiceSeconds(item.duration)
      body.textContent = '[语音]' + (secs ? ' ' + secs + '"' : '')
      return body
    }
    body.textContent = item.content
    return body
  }

  var modalStack = []

  function closeModal() {
    var m = doc.querySelector('.wcef-modal-backdrop')
    if (m && m.parentNode) m.parentNode.removeChild(m)
    modalStack = []
    doc.removeEventListener('keydown', onModalKey)
  }

  function onModalKey(e) { if (e.key === 'Escape') closeModal() }

  function renderModal() {
    var top = modalStack[modalStack.length - 1]
    var backdrop = doc.querySelector('.wcef-modal-backdrop')
    if (!backdrop) {
      backdrop = el('div', 'wcef-modal-backdrop')
      backdrop.addEventListener('click', function (e) { if (e.target === backdrop) closeModal() })
      doc.body.appendChild(backdrop)
      doc.addEventListener('keydown', onModalKey)
    }
    backdrop.replaceChildren()
    var modal = el('div', 'wcef-modal')
    modal.setAttribute('role', 'dialog')
    modal.setAttribute('aria-modal', 'true')
    var head = el('div', 'wcef-modal-head')
    if (modalStack.length > 1) {
      var back = el('button', 'wcef-modal-btn', '返回')
      back.type = 'button'
      back.addEventListener('click', function () { modalStack.pop(); renderModal() })
      head.appendChild(back)
    }
    head.appendChild(el('h2', 'wcef-modal-title', top.title))
    var close = el('button', 'wcef-modal-btn', '关闭')
    close.type = 'button'
    close.addEventListener('click', closeModal)
    head.appendChild(close)
    var body = el('div', 'wcef-modal-body')
    if (!top.items.length) body.appendChild(el('div', 'wcef-empty', '没有可显示的内容'))
    top.items.forEach(function (item) {
      var row = el('div', 'wcef-rec')
      row.setAttribute('data-wcef-render-type', item.renderType)
      row.appendChild(el('div', 'wcef-rec-avatar', (item.name || '?').slice(0, 1)))
      var main = el('div', 'wcef-rec-main')
      var meta = el('div', 'wcef-rec-meta')
      meta.appendChild(el('span', 'wcef-rec-name', item.name || ''))
      meta.appendChild(el('span', '', item.time || ''))
      main.appendChild(meta)
      main.appendChild(renderRecordBody(item, function (title, xml) {
        modalStack.push({ title: title, items: parseRecord(xml) })
        renderModal()
      }))
      row.appendChild(main)
      body.appendChild(row)
    })
    modal.appendChild(head)
    modal.appendChild(body)
    backdrop.appendChild(modal)
  }

  function openChatHistory(card) {
    var title = card.getAttribute('data-title') || '聊天记录'
    var xml = decodeB64Utf8(card.getAttribute('data-record-item-b64') || '')
    modalStack = [{ title: title, items: parseRecord(xml) }]
    renderModal()
  }

  // ---- wiring -------------------------------------------------------------
  doc.addEventListener('click', function (e) {
    var target = e.target && e.target.closest ? e.target : null
    if (!target) return
    var card = target.closest('[data-wce-chat-history="1"]')
    if (card) { e.preventDefault(); openChatHistory(card); return }
    var bubble = target.closest('.wechat-voice-bubble')
    if (bubble) {
      var wrap = bubble.closest('.wechat-voice-wrapper')
      var audio = wrap ? wrap.querySelector('audio') : null
      if (audio) toggleAudio(audio, bubble)
      else { bubble.classList.add('wcef-no-audio'); bubble.title = '语音文件未导出' }
      return
    }
    var qbtn = target.closest('[data-wce-quote-voice-btn="1"]')
    if (qbtn && !qbtn.disabled) {
      var qwrap = qbtn.closest('[data-wce-quote-voice-wrapper="1"]')
      toggleAudio(qwrap ? qwrap.querySelector('[data-wce-quote-voice-audio="1"]') : null, qbtn)
    }
  })

  doc.addEventListener('keydown', function (e) {
    if (e.key !== 'Enter' && e.key !== ' ') return
    var card = e.target && e.target.closest ? e.target.closest('[data-wce-chat-history="1"]') : null
    if (card) { e.preventDefault(); openChatHistory(card) }
  })

  // Missing local media degrade to a visible placeholder instead of a broken image.
  doc.addEventListener('error', function (e) {
    var img = e.target
    if (!img || img.tagName !== 'IMG' || img.getAttribute('data-wcef-failed')) return
    if (!img.closest || !img.closest('#wceMessageList')) return
    img.setAttribute('data-wcef-failed', '1')
    var span = el('span', 'wcef-media-missing', '[' + (img.getAttribute('alt') || '图片') + '] 未能加载')
    var holder = img.closest('a') || img
    if (holder.parentNode) holder.parentNode.replaceChild(span, holder)
  }, true)

  function init() {
    var banner = byId('wceJsMissing')
    if (banner && banner.parentNode) banner.parentNode.removeChild(banner)
    syncFolderSessions()
    var ss = byId('sessionSearchInput')
    if (ss) ss.addEventListener('input', filterSessions)
    var sc = byId('sessionSearchClear')
    if (sc) sc.addEventListener('click', function () { if (ss) { ss.value = ''; filterSessions(); ss.focus() } })
    var filter = byId('messageTypeFilter')
    if (filter) filter.addEventListener('change', function () { clearHits(); lastQuery = ''; applyFilter() })
    var prev = byId('wceLoadPrevBtn')
    if (prev) prev.addEventListener('click', function () { loadPreviousPage() })
    var sbtn = byId('wceMessageSearchBtn')
    if (sbtn) sbtn.addEventListener('click', runSearch)
    var sin = byId('wceMessageSearchInput')
    if (sin) sin.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); runSearch() } })
    var sprev = byId('wceMessageSearchPrev')
    if (sprev) sprev.addEventListener('click', function () { if (hits.length) focusHit(hitIndex - 1) })
    var snext = byId('wceMessageSearchNext')
    if (snext) snext.addEventListener('click', function () { if (hits.length) focusHit(hitIndex + 1); else runSearch() })
    var dbtn = byId('wceDateJumpBtn')
    if (dbtn) dbtn.addEventListener('click', jumpToDate)
    updatePager()
    applyFilter()
    var container = byId('messageContainer')
    if (container) container.scrollTop = container.scrollHeight
    doc.documentElement.setAttribute('data-wcef-ready', '1')
  }

  if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', init)
  else init()
})()
"""
