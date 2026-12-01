"""Fork switch: run without upstream's closed native core.

Standalone mode is this fork's default. The closed `wechatdb` client/broker is
not shipped, so the backend reads the decrypted sqlite copies under
`output/databases/<account>/` and keeps them fresh with `standalone_sync`.

Set `WECHAT_TOOL_STANDALONE=0` only to run upstream's native-core path with
upstream's own signed components present.
"""

from __future__ import annotations

import os

ENV_STANDALONE = "WECHAT_TOOL_STANDALONE"


def is_standalone() -> bool:
    return str(os.environ.get(ENV_STANDALONE, "1") or "").strip() != "0"
