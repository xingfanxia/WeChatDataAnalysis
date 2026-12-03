"""Fork-local message edits: an overlay on the fork's own views; never writes to WeChat (fork).

- `store.py`: `<output>/databases/<account>/local_edits.db`, one row per operation, bound to the
  target row's identity and keeping its full before-image.
- `overlay.py`: applied where rows become API items (chat list, context window, search, exports).
- `revoked.py`: retained originals of revoked messages (`revokedOriginal`).
- `service.py`: create / undo / list (UI only; `routers/local_edits.py`).

Docs: docs/fork/local-edits.md.
"""

from .overlay import (
    annotate_export,
    chunk_line_filter,
    HiddenIndex,
    HiddenServerIds,
    drop_hidden_items,
    drop_hidden_revoke_records,
    drop_private,
    export_marker_html,
    export_marker_text,
    export_rows,
    export_summary,
    export_warning,
    extra_scan,
    finish_page,
    hidden_digest,
    hidden_fts_sql,
    hidden_local_ids_sql,
    hidden_row_test,
    hidden_snapshot,
    quoting_cache_tag,
    is_hidden,
    local_anchor,
    overlay_list,
    overlay_search,
    overlay_session_previews,
    overlay_window,
)
from .revoked import attach_revoked_originals
from .rows import captured_row
from .store import StoreUnreadable

__all__ = [
    "HiddenIndex", "HiddenServerIds", "StoreUnreadable", "annotate_export", "drop_hidden_items", "drop_hidden_revoke_records", "attach_revoked_originals", "captured_row", "chunk_line_filter", "drop_private", "export_marker_html", "export_marker_text", "export_rows",
    "export_summary", "export_warning", "extra_scan", "finish_page", "hidden_digest", "hidden_fts_sql", "hidden_local_ids_sql", "hidden_row_test", "hidden_snapshot", "quoting_cache_tag", "is_hidden", "local_anchor", "overlay_list",
    "overlay_search", "overlay_session_previews", "overlay_window",
]
