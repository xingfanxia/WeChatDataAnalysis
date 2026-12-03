"""Fork stylesheets for exports written in standalone mode.

`_PAGE_CSS` and the contact card rules come from upstream's own open contacts
export stylesheet (`frontend/pages/contacts.vue`, commit 8616950). Everything
else is written for the fork against the open HTML templates in
`routers/record_export.py`, `routers/chat_contacts.py`, `sns_export_service.py`
and `chat_export_service.py`.
"""

from __future__ import annotations

_PAGE_CSS = (
    ":root{--page:#ededed;--panel:#fff;--soft:#f7f7f7;--hover:#f5f7f5;--line:#e2e5e2;--line-strong:#d3d7d3;"
    "--text:#191919;--secondary:#555b56;--muted:#6d746e;--green:#07c160;--green-dark:#058f48;--green-soft:#e9f8ef;"
    "--red:#e64340;--amber:#b7791f}"
    "*{box-sizing:border-box;letter-spacing:0}"
    "html,body{margin:0;min-height:100%;background:var(--page);color:var(--text);"
    'font:13px/1.45 "Segoe UI","PingFang SC","Microsoft YaHei UI",sans-serif}'
    ".records-page{width:100%;min-height:100vh;padding:16px}"
    ".records-frame{width:min(100%,1400px);min-height:calc(100vh - 32px);margin:0 auto;overflow:hidden;"
    "border:1px solid var(--line-strong);border-radius:8px;background:var(--panel)}"
    ".masthead{position:sticky;z-index:5;top:0;display:flex;min-height:76px;align-items:center;"
    "justify-content:space-between;gap:24px;padding:14px 18px;border-bottom:1px solid var(--line);"
    "background:rgba(255,255,255,.96)}"
    ".masthead h1{margin:0;font-size:21px;font-weight:500;line-height:1.3}"
    ".masthead .count{display:block;margin-top:2px;color:var(--muted);font-size:13px}"
    ".masthead .count strong{margin:0 3px;color:var(--secondary);font-size:14px;font-weight:500}"
    ".export-meta{max-width:55%;color:var(--muted);font-size:12px;text-align:right;overflow-wrap:anywhere}"
    ".section-bar{display:flex;min-height:50px;align-items:center;justify-content:space-between;gap:16px;"
    "padding:0 18px;border-bottom:1px solid var(--line);background:var(--soft)}"
    ".section-bar strong{font-size:14px;font-weight:500}.section-bar span{color:var(--muted)}"
    ".empty,.empty-state{display:grid;min-height:260px;place-items:center;color:var(--muted)}"
    "@media(max-width:640px){.records-page{padding:0}.records-frame{min-height:100vh;border:0;border-radius:0}"
    ".masthead{align-items:flex-start;flex-direction:column;gap:7px;padding:14px 16px}"
    ".export-meta{max-width:100%;text-align:left}}"
)

CONTACTS_CSS = _PAGE_CSS + (
    ".contact-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:0 14px;padding:2px 14px 18px}"
    ".contact-card{min-width:0;padding:14px 8px 12px;border-bottom:1px solid var(--line);border-radius:6px}"
    ".contact-card:hover{background:var(--hover)}"
    ".contact-head{display:grid;grid-template-columns:50px minmax(0,1fr);align-items:start;gap:11px;min-width:0}"
    "figure{width:50px;margin:0;text-align:center}"
    ".avatar-frame{position:relative;width:50px;height:50px;overflow:hidden;border-radius:8px;background:var(--green-soft)}"
    ".contact-avatar{position:absolute;inset:0;display:grid;width:100%;height:100%;place-items:center;object-fit:cover}"
    ".contact-avatar.fallback{color:var(--green-dark);font-size:15px;font-weight:500}"
    ".identity-fields,.contact-details{min-width:0}.contact-details{margin-top:8px}"
    ".contact-field{display:grid;grid-template-columns:76px minmax(0,1fr);gap:7px;min-width:0;padding:3px 0}"
    ".contact-field span{color:var(--muted);font-size:12px;white-space:nowrap}"
    ".contact-field b{min-width:0;color:var(--secondary);font-size:12px;font-weight:400;line-height:1.45;overflow-wrap:anywhere}"
    ".empty-value{color:#a6aca7}"
    "@media(max-width:1100px){.contact-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}"
    "@media(max-width:640px){.contact-grid{grid-template-columns:minmax(0,1fr);padding-inline:9px}}"
)

_ENTRY_CSS = (
    ".records-grid{display:grid;gap:0 14px;padding:4px 14px 18px}"
    ".records-grid.mini,.records-grid.finder{grid-template-columns:repeat(2,minmax(0,1fr))}"
    ".records-grid.payments{grid-template-columns:minmax(0,1fr)}"
    ".records-grid.biz{grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;padding-top:14px}"
    ".mini-entry,.finder-entry,.ledger-row{position:relative;display:flex;min-width:0;align-items:flex-start;gap:12px;"
    "padding:14px 8px;border-bottom:1px solid var(--line);border-radius:6px;color:inherit;text-decoration:none}"
    ".mini-entry:hover,.finder-entry:hover,.ledger-row:hover{background:var(--hover)}"
    ".entry-visual,.finder-visual,.ledger-avatar,.biz-avatar{position:relative;flex:0 0 auto;width:48px;height:48px;"
    "overflow:hidden;border-radius:8px;background:var(--green-soft)}"
    ".finder-visual{width:64px;height:64px}"
    ".entry-image{display:grid;width:100%;height:100%;place-items:center;object-fit:cover}"
    ".entry-image.fallback{color:var(--green-dark);font-size:16px;font-weight:500}"
    ".entry-content{min-width:0;flex:1}"
    ".entry-head,.entry-title-row{display:flex;min-width:0;align-items:baseline;justify-content:space-between;gap:10px}"
    ".entry-head strong,.entry-title-row strong{min-width:0;overflow:hidden;font-size:14px;font-weight:500;"
    "text-overflow:ellipsis;white-space:nowrap}"
    ".entry-head time{flex:0 0 auto;color:var(--muted);font-size:12px}"
    ".entry-content p{margin:4px 0 0;color:var(--secondary);font-size:12px;overflow-wrap:anywhere}"
    ".entry-meta{margin-top:4px;color:var(--muted);font-size:12px;overflow-wrap:anywhere}"
    ".entry-meta.accent{color:var(--green-dark)}"
    ".tag{display:inline-block;flex:0 0 auto;padding:1px 8px;border-radius:999px;background:var(--soft);"
    "color:var(--muted);font-size:11px;line-height:18px;white-space:nowrap}"
    ".tag.live{background:#fdecec;color:var(--red)}.tag.replay{background:var(--green-soft);color:var(--green-dark)}"
    ".tag.paid{background:#fff4e0;color:var(--amber)}"
    ".tag.received{background:var(--green-soft);color:var(--green-dark)}"
    ".tag.pending{background:#fff4e0;color:var(--amber)}.tag.returned,.tag.expired{background:var(--soft);color:var(--muted)}"
    ".finder-entry>.tag{position:absolute;top:14px;right:36px}"
    ".open-action{position:absolute;top:14px;right:10px;color:var(--green-dark);font-size:14px}"
    ".open-action.muted{color:#b9beba}"
    ".ledger-route{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin-top:4px;color:var(--secondary);font-size:12px}"
    ".ledger-route i{margin-right:4px;color:var(--muted);font-style:normal}"
    ".ledger-route b{color:var(--muted);font-weight:400}"
    ".ledger-meta{display:flex;flex-wrap:wrap;gap:4px 12px;margin-top:4px;color:var(--muted);font-size:12px}"
    ".ledger-amount{flex:0 0 auto;align-self:center;color:var(--text);font-size:16px;font-weight:500;white-space:nowrap}"
    ".ledger-amount.red{color:var(--red)}.ledger-amount.muted{color:var(--muted);font-size:12px;font-weight:400}"
    ".biz-entry{display:flex;min-width:0;flex-direction:column;overflow:hidden;border:1px solid var(--line);"
    "border-radius:8px;background:var(--panel)}"
    ".biz-entry>p{margin:8px 12px 0;color:var(--secondary);font-size:12px;overflow-wrap:anywhere}"
    ".biz-entry>time{display:block;margin:6px 12px 10px;color:var(--muted);font-size:12px}"
    ".biz-main{position:relative;display:block;aspect-ratio:2.35/1;overflow:hidden;background:#d9ddd9;color:#fff;text-decoration:none}"
    ".biz-main img{display:block;width:100%;height:100%;object-fit:cover}"
    ".biz-cover-fallback{display:grid;width:100%;height:100%;place-items:center;color:var(--muted);font-size:13px}"
    ".biz-cover-shade{position:absolute;inset:0;background:linear-gradient(180deg,transparent 40%,rgba(0,0,0,.6))}"
    ".biz-main h2{position:absolute;right:12px;bottom:8px;left:12px;margin:0;font-size:15px;font-weight:500;line-height:1.35}"
    ".biz-sub-row{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:9px 12px;"
    "border-top:1px solid var(--line);color:var(--text);font-size:13px;text-decoration:none}"
    ".biz-sub-row span{color:var(--muted)}"
    ".payment-entry{padding:12px}"
    ".biz-source{display:flex;align-items:center;gap:10px}.biz-source .biz-avatar{width:32px;height:32px}"
    ".payment-entry h2{margin:10px 0 0;font-size:15px;font-weight:500}"
    ".payment-entry p{margin:6px 0 0;color:var(--secondary);font-size:12px;white-space:pre-wrap;overflow-wrap:anywhere}"
    ".payment-entry time{display:block;margin-top:8px;color:var(--muted);font-size:12px}"
    "@media(max-width:1100px){.records-grid.biz{grid-template-columns:repeat(2,minmax(0,1fr))}}"
    "@media(max-width:760px){.records-grid.mini,.records-grid.finder,.records-grid.biz{grid-template-columns:minmax(0,1fr)}}"
)

RECORDS_PROJECT_CSS = _PAGE_CSS + _ENTRY_CSS

RECORDS_GENERIC_CSS = _PAGE_CSS + (
    ".page{width:min(100%,960px);margin:0 auto;padding:16px}"
    ".mast{padding:14px 18px;border:1px solid var(--line-strong);border-radius:8px 8px 0 0;background:var(--panel)}"
    ".mast h1{margin:0;font-size:21px;font-weight:500}"
    ".meta{margin-top:2px;color:var(--muted);font-size:12px;overflow-wrap:anywhere}"
    "main{padding:6px 14px 14px;border:1px solid var(--line-strong);border-top:0;border-radius:0 0 8px 8px;background:var(--panel)}"
    ".message{display:flex;align-items:flex-start;gap:12px;padding:12px 4px;border-bottom:1px solid var(--line)}"
    ".message:last-child{border-bottom:0}"
    ".avatar{display:grid;flex:0 0 auto;width:40px;height:40px;overflow:hidden;place-items:center;border-radius:6px;"
    "background:var(--green-soft);color:var(--green-dark);font-weight:500}"
    ".avatar img{width:100%;height:100%;object-fit:cover}"
    ".message-body{min-width:0;flex:1}"
    ".message-body header{display:flex;align-items:baseline;justify-content:space-between;gap:10px}"
    ".message-body header strong{min-width:0;overflow:hidden;font-weight:500;text-overflow:ellipsis;white-space:nowrap}"
    ".message-body header time{flex:0 0 auto;color:var(--muted);font-size:12px}"
    ".content{margin-top:6px}"
    ".bubble{display:inline-block;max-width:100%;padding:8px 12px;border-radius:6px;background:var(--soft);"
    "white-space:pre-wrap;overflow-wrap:anywhere}"
    ".bubble b{font-weight:500}"
    ".link{display:flex;max-width:420px;align-items:center;gap:10px;padding:8px;border:1px solid var(--line);"
    "border-radius:6px;color:inherit;text-decoration:none}"
    ".link img{width:64px;height:64px;border-radius:4px;object-fit:cover}.link p{margin:2px 0 0;color:var(--muted);font-size:12px}"
    ".payment{display:inline-flex;align-items:center;gap:10px;padding:8px 12px;border-radius:6px;background:#fdf3e7}"
    ".payment>span{display:grid;width:28px;height:28px;place-items:center;border-radius:50%;background:#fa9d3b;color:#fff}"
    ".payment p{margin:2px 0 0;color:var(--secondary);font-size:12px}.payment small{color:var(--muted)}"
    "pre{margin:0;padding:8px;overflow:auto;border-radius:6px;background:var(--soft);font-size:12px;white-space:pre-wrap}"
    "@media(max-width:640px){.page{padding:0}.mast,main{border-radius:0;border-inline:0}}"
)

SNS_PATCH_CSS = """
/* fork: Moments export layout pieces that are not Tailwind utilities */
body { margin: 0; font-family: "PingFang SC", "Microsoft YaHei UI", "Segoe UI", sans-serif; }
.wse-sns-page { box-sizing: border-box; }
.wse-sns-cover { margin-bottom: 28px; }
.wse-sns-post-list { display: block; }
.wse-sns-post { box-sizing: border-box; }
.wse-sns-post-row { min-width: 0; }
.wse-live-photo { overflow: hidden; }
.wse-live-photo video {
  position: absolute; inset: 0; width: 100%; height: 100%;
  object-fit: cover; opacity: 0; transition: opacity .2s ease; pointer-events: none;
}
.wse-live-photo:hover video { opacity: 1; }
.wse-media-missing {
  display: flex; align-items: center; justify-content: center; width: 116px; height: 116px;
  border: 1px dashed #d1d5db; border-radius: 2px; background: #f9fafb; color: #9ca3af; font-size: 11px;
}
.wse-media-missing.wse-media-missing--inline {
  display: inline-flex; width: 40px; height: 40px; border-radius: 6px; font-size: 10px;
  vertical-align: middle; text-align: center; line-height: 1.2;
}
""".strip()

CHAT_PATCH_CSS = """
/* fork: chat export viewer pieces that the app's own CSS does not define */
html, body { margin: 0; }
.wce-root { width: 100%; }
.wce-session-panel { width: var(--session-list-width, 295px); }
.h-\\[calc\\(80px\\/var\\(--dpr\\)\\)\\] { height: calc(80px / var(--dpr, 1)); }
.w-\\[calc\\(45px\\/var\\(--dpr\\)\\)\\] { width: calc(45px / var(--dpr, 1)); }
.h-\\[calc\\(45px\\/var\\(--dpr\\)\\)\\] { height: calc(45px / var(--dpr, 1)); }
.w-\\[calc\\(42px\\/var\\(--dpr\\)\\)\\] { width: calc(42px / var(--dpr, 1)); }
.h-\\[calc\\(42px\\/var\\(--dpr\\)\\)\\] { height: calc(42px / var(--dpr, 1)); }
.w-\\[40px\\] { width: 40px; } .h-\\[40px\\] { height: 40px; } .h-\\[60px\\] { height: 60px; }
.ml-3 { margin-left: 12px; } .mr-3 { margin-right: 12px; }
.bg-\\[\\#DEDEDE\\] { background-color: #dedede; }
.hover\\:bg-\\[\\#F5F5F5\\]:hover { background-color: #f5f5f5; }
.group:hover .group-hover\\:bg-\\[\\#E1E1E1\\] { background-color: #e1e1e1; }
.text-\\[\\#9e9e9e\\] { color: #9e9e9e; }
.wce-chat-header { display: flex; align-items: center; gap: 12px; min-height: 56px; padding: 0 16px; box-sizing: border-box; }
.wce-chat-title { margin: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.wce-chat-tools { display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: 8px; min-width: 0; }
.wce-tool-group { display: flex; align-items: center; gap: 4px; }
.wce-tool-input {
  height: 28px; box-sizing: border-box; padding: 0 8px; border: 1px solid #d9d9d9; border-radius: 6px;
  background: #fff; color: #191919; font-size: 12px; outline: none;
}
.wce-tool-input:focus { border-color: #07c160; }
.wce-tool-search { width: 150px; }
.wce-tool-date { width: 132px; }
.wce-tool-btn {
  height: 28px; min-width: 28px; padding: 0 8px; border: 1px solid #d9d9d9; border-radius: 6px;
  background: #fff; color: #333; font-size: 12px; cursor: pointer;
}
.wce-tool-btn:hover { border-color: #07c160; color: #07c160; }
.wce-tool-btn:disabled { opacity: .5; cursor: default; }
.wce-tool-status { min-width: 0; color: #8a8f99; font-size: 12px; white-space: nowrap; }
.wce-pager { display: flex; align-items: center; justify-content: center; gap: 10px; margin: 0 0 16px; }
.wce-pager-btn {
  padding: 4px 14px; border: 1px solid #d9d9d9; border-radius: 999px; background: #fff;
  color: #576b95; font-size: 12px; cursor: pointer;
}
.wce-pager-btn:disabled { opacity: .5; cursor: default; }
.wce-pager-status { color: #9e9e9e; font-size: 12px; }
.wce-system { text-align: center; }
.wce-avatar { flex-shrink: 0; }
[data-wcef-hidden="1"] { display: none !important; }
.wcef-hit > .wce-msg-row, .wcef-hit > .wce-system { border-radius: 6px; box-shadow: 0 0 0 2px rgba(250, 204, 21, .55); }
.wcef-hit-current > .wce-msg-row, .wcef-hit-current > .wce-system { box-shadow: 0 0 0 2px rgba(7, 193, 96, .9); }
.wcef-media-missing {
  display: inline-flex; align-items: center; justify-content: center; min-width: 120px; min-height: 60px; padding: 8px 12px;
  border: 1px dashed #c9ccd1; border-radius: 4px; background: #f7f7f7; color: #8a8f99; font-size: 12px;
}
.wechat-voice-bubble { cursor: pointer; }
.wechat-voice-bubble.wcef-playing .voice-wave-2, .wechat-voice-bubble.wcef-playing .voice-wave-3 { animation: wcef-wave 1s infinite; }
.wechat-voice-bubble.wcef-no-audio { cursor: not-allowed; opacity: .7; }
@keyframes wcef-wave { 0%, 100% { opacity: 1; } 50% { opacity: .2; } }

/* index page */
.wce-index { min-height: 100vh; background: #ededed; font-family: "PingFang SC", "Microsoft YaHei UI", "Segoe UI", sans-serif; }
.wce-index-container { box-sizing: border-box; width: min(100%, 760px); margin: 0 auto; padding: 32px 16px; }
.wce-index-heading { margin-bottom: 16px; }
.wce-index-title { margin: 0; color: #191919; font-size: 22px; font-weight: 600; }
.wce-index-sub { margin: 6px 0 0; color: #8a8f99; font-size: 12px; }
.wce-index-card { overflow: hidden; border: 1px solid #e2e5e2; border-radius: 8px; background: #fff; }
.wce-index-item { display: flex; align-items: center; gap: 12px; padding: 12px 16px; border-bottom: 1px solid #f0f0f0; color: inherit; text-decoration: none; }
.wce-index-item:last-child { border-bottom: 0; }
.wce-index-item:hover { background: #f5f5f5; }
.wce-session-avatar { flex: 0 0 auto; width: 44px; height: 44px; overflow: hidden; border-radius: 6px; background: #d1d5db; }
.wce-session-avatar img { display: block; width: 100%; height: 100%; object-fit: cover; }
.wce-session-meta { min-width: 0; }
.wce-session-name { overflow: hidden; color: #191919; font-size: 14px; text-overflow: ellipsis; white-space: nowrap; }
.wce-session-sub { margin-top: 2px; color: #8a8f99; font-size: 12px; }

/* merged-records dialog */
.wcef-modal-backdrop { position: fixed; inset: 0; z-index: 1000; display: flex; align-items: center; justify-content: center; padding: 16px; background: rgba(0, 0, 0, .45); }
.wcef-modal {
  display: flex; flex-direction: column; width: min(100%, 560px); max-height: min(86vh, 760px); overflow: hidden;
  border-radius: 10px; background: #f5f5f5; box-shadow: 0 20px 50px rgba(0, 0, 0, .25);
  font-family: "PingFang SC", "Microsoft YaHei UI", "Segoe UI", sans-serif;
}
.wcef-modal-head { display: flex; align-items: center; gap: 8px; padding: 12px 14px; border-bottom: 1px solid #e5e5e5; background: #ededed; }
.wcef-modal-title { flex: 1; min-width: 0; margin: 0; overflow: hidden; color: #191919; font-size: 15px; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
.wcef-modal-btn { padding: 4px 10px; border: 1px solid #d9d9d9; border-radius: 6px; background: #fff; color: #333; font-size: 12px; cursor: pointer; }
.wcef-modal-body { flex: 1; overflow-y: auto; padding: 8px 14px 14px; }
.wcef-rec { display: flex; gap: 10px; padding: 10px 0; border-bottom: 1px solid #e8e8e8; }
.wcef-rec:last-child { border-bottom: 0; }
.wcef-rec-avatar { display: flex; flex: 0 0 auto; width: 36px; height: 36px; align-items: center; justify-content: center; overflow: hidden; border-radius: 4px; background: #4b5563; color: #fff; font-size: 12px; font-weight: 700; }
.wcef-rec-main { min-width: 0; flex: 1; }
.wcef-rec-meta { display: flex; justify-content: space-between; gap: 8px; color: #8a8f99; font-size: 12px; }
.wcef-rec-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.wcef-rec-body { margin-top: 4px; color: #191919; font-size: 14px; line-height: 1.55; white-space: pre-wrap; overflow-wrap: anywhere; }
.wcef-rec-body img, .wcef-rec-body video { display: block; max-width: 240px; max-height: 240px; border-radius: 4px; }
.wcef-rec-link { display: block; padding: 8px 10px; border-radius: 4px; background: #fff; color: inherit; text-decoration: none; }
.wcef-rec-link small { display: block; margin-top: 2px; color: #8a8f99; }
.wcef-rec-nested { display: block; width: 100%; padding: 8px 10px; border: 0; border-radius: 4px; background: #fff; text-align: left; cursor: pointer; font: inherit; }
.wcef-rec-nested small { display: block; margin-top: 2px; color: #8a8f99; }
.wcef-rec-file { display: block; padding: 8px 10px; border-radius: 4px; background: #fff; }
.wcef-rec-file small { display: block; margin-top: 2px; color: #8a8f99; }
.wcef-rec-length { display: block; margin-top: 2px; color: #8a8f99; font-size: 12px; }
.wcef-empty { padding: 24px 0; color: #8a8f99; text-align: center; }
""".strip()
