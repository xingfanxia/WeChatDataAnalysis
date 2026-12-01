"""Fork: exports in standalone mode are written unsealed.

Upstream seals every export with two closed components: the `wce_integrity`
extension (stylesheets, the HTML viewer runtime, hash manifests and signatures)
and the native core (WES1/WES2 manifest seals, WEC1 encryption). Standalone mode
ships neither, so export code asks `sealing_enabled()` before touching them and
otherwise writes plain files:

- no `_integrity/` entries, `*.wce` / `*.wce.sig` / `*.signature.wes` sidecars or
  `assets/_wce/` runtime files; responses report `sealStatus: "unsealed"`;
- stylesheets and the chat HTML viewer runtime come from this package (written
  for the fork from the open HTML templates and the app's own built UI CSS);
- encrypted (WEC1) exports are refused with a clear error.

Nothing here imitates a seal. See `docs/fork/exports.md`.
"""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any, Optional

from ..standalone import is_standalone
from .chat_runtime import CHAT_RUNTIME_JS, page_fragment_js
from .styles import (
    CHAT_PATCH_CSS,
    CONTACTS_CSS,
    RECORDS_GENERIC_CSS,
    RECORDS_PROJECT_CSS,
    SNS_PATCH_CSS,
)

SEAL_STATUS_UNSEALED = "unsealed"
ENCRYPTION_UNAVAILABLE_MESSAGE = "独立模式不支持加密导出（WEC1 加密依赖上游闭源的原生核心）。请关闭加密后重试。"

CHAT_CSS_ASSET = "assets/chat-export.css"
CHAT_JS_ASSET = "assets/chat-export.js"
SNS_CSS_ASSET = "assets/sns.css"


def sealing_enabled() -> bool:
    """True only when upstream's closed integrity/native export components are in use."""
    return not is_standalone()


def check_encryption_allowed(encrypt: bool) -> None:
    """Raise ValueError for an encrypted export request in standalone mode."""
    if encrypt and not sealing_enabled():
        raise ValueError(ENCRYPTION_UNAVAILABLE_MESSAGE)


def unsealed_file_response_fields() -> dict[str, str]:
    """Response fields of a single-file export that was written without sidecars."""
    return {
        "sealStatus": SEAL_STATUS_UNSEALED,
        "integrityManifestPath": "",
        "integritySignaturePath": "",
        "nativeIntegrityManifestPath": "",
        "nativeIntegritySignaturePath": "",
        "authoritativeSealFormat": SEAL_STATUS_UNSEALED,
    }


def write_html_file(path: Path, document: str) -> None:
    """Write a self-contained HTML export as-is (no integrity runtime, no sidecars)."""
    target = Path(path)
    temp_path = target.with_name(target.name + ".tmp")
    temp_path.write_text(str(document or ""), encoding="utf-8", newline="\n")
    temp_path.replace(target)


def link_stylesheet(document: str, href: str) -> str:
    """Add a plain `<link rel="stylesheet">` to an exported page (what upstream's folder mode does)."""
    text = str(document or "")
    tag = f'<link rel="stylesheet" href="{html.escape(str(href or ""), quote=True)}" />'
    if re.search(r"(?i)</head>", text):
        return re.sub(r"(?i)</head>", lambda _m: tag + "\n</head>", text, count=1)
    return tag + "\n" + text


_VUE_SCOPED_ATTR_RE = re.compile(r"\[data-v-[0-9a-f]{8}\]", flags=re.IGNORECASE)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        try:
            return path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            return ""


def _ui_css(ui_public_dir: Optional[Path], chunk_globs: tuple[str, ...]) -> tuple[str, list[str]]:
    """Return the built app's entry CSS plus selected page chunks, Vue scoped selectors stripped.

    The export HTML reuses the chat/Moments page markup (Tailwind utilities and the
    app's `wechat-*` component classes), so the app's own CSS bundle styles it.
    """
    warnings: list[str] = []
    if ui_public_dir is None:
        warnings.append("WARN: built UI not found; HTML export uses the fork fallback styles only.")
        return "", warnings
    nuxt_dir = Path(ui_public_dir) / "_nuxt"
    entries = sorted(nuxt_dir.glob("entry.*.css"), key=lambda p: p.stat().st_size if p.is_file() else 0, reverse=True)
    if not entries:
        warnings.append("WARN: built UI CSS not found; HTML export uses the fork fallback styles only.")
        return "", warnings
    parts = [_VUE_SCOPED_ATTR_RE.sub("", _read_text(entries[0]))]
    for pattern in chunk_globs:
        for chunk in sorted(p for p in nuxt_dir.glob(pattern) if p.is_file()):
            parts.append(_VUE_SCOPED_ATTR_RE.sub("", _read_text(chunk)))
    return "\n\n".join(part for part in parts if part), warnings


def _resolve_ui_public_dir() -> Optional[Path]:
    from ..chat_export_service import _resolve_ui_public_dir as resolve  # lazy: avoids an import cycle

    return resolve()


def chat_css(ui_public_dir: Optional[Path], report: Optional[dict[str, Any]] = None) -> str:
    """Stylesheet for the chat HTML export (shared by every page of one export)."""
    base, warnings = _ui_css(ui_public_dir, ("*_username_*.css", "useChatHistoryWindows.*.css"))
    if report is not None:
        for warning in warnings:
            try:
                report.setdefault("errors", []).append(warning)
            except Exception:
                pass
    return (base + "\n\n" + CHAT_PATCH_CSS).strip() + "\n"


def export_css(kind: str) -> str:
    """Fork stylesheet for one export kind (the closed module's `export_css` counterpart)."""
    key = str(kind or "").strip()
    if key == "contacts":
        return CONTACTS_CSS
    if key == "records-project":
        return RECORDS_PROJECT_CSS
    if key == "records-generic":
        return RECORDS_GENERIC_CSS
    if key == "sns":
        base, _warnings = _ui_css(_resolve_ui_public_dir(), ())
        return (base + "\n\n" + SNS_PATCH_CSS).strip() + "\n"
    if key == "chat":
        return chat_css(_resolve_ui_public_dir())
    raise ValueError(f"unknown export stylesheet: {key}")


def chat_runtime_js() -> str:
    """The chat HTML viewer runtime (paging, search, date jump, filters, voice, merged records)."""
    return CHAT_RUNTIME_JS


__all__ = [
    "CHAT_CSS_ASSET",
    "CHAT_JS_ASSET",
    "ENCRYPTION_UNAVAILABLE_MESSAGE",
    "SEAL_STATUS_UNSEALED",
    "SNS_CSS_ASSET",
    "chat_css",
    "chat_runtime_js",
    "check_encryption_allowed",
    "export_css",
    "link_stylesheet",
    "page_fragment_js",
    "sealing_enabled",
    "unsealed_file_response_fields",
    "write_html_file",
]
