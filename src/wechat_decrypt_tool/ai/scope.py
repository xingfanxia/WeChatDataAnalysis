"""Question scope, enforced in code rather than requested in the prompt.

A scope is either the whole account or a set of conversations. Under a
restricted scope:

- only tools that take a conversation argument are offered to the model;
- that argument is pinned: values outside the scope are refused, a missing
  value is filled in (single conversation) or required (several);
- list-valued conversation arguments are intersected with the scope;
- every tool result is filtered: lines citing a message from a conversation
  outside the scope are dropped before the model sees them.

Tools are recognised by their input schema, not by name, so tools added to the
registry later are covered. Registry conventions (agent_api/tools): a
conversation is passed as `chat` (or `group`), which accepts a username or a
display name; list forms use `chats`; a message is passed as `ref`, the
`[[msg:<session>|<id>]]` tag, whose session must be in scope.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Optional

from ..agent_api.registry import MESSAGE_REF_RE, ToolSpec

SINGLE_SESSION_PARAMS = ("chat", "group", "username", "session_username", "session", "conversation", "talker")
MULTI_SESSION_PARAMS = ("chats", "usernames", "session_usernames", "sessions", "conversations")
REF_PARAMS = ("ref", "message_ref")
# The assistant always works on the account selected in the UI.
PINNED_CONTEXT_PARAMS = ("account",)


@dataclass
class ScopeSession:
    username: str
    name: str = ""


@dataclass
class Scope:
    sessions: list[ScopeSession] = field(default_factory=list)

    @property
    def restricted(self) -> bool:
        return bool(self.sessions)

    @property
    def usernames(self) -> list[str]:
        return [s.username for s in self.sessions]

    def allows(self, username: str) -> bool:
        return not self.restricted or username in self.usernames

    def resolve(self, value: str) -> Optional[str]:
        """The scope username a tool argument refers to (by username or display name)."""

        text = str(value or "").strip()
        for session in self.sessions:
            if text == session.username:
                return session.username
        folded = text.casefold()
        matches = [s.username for s in self.sessions if s.name and s.name.casefold() == folded]
        return matches[0] if len(matches) == 1 else None

    def describe(self) -> str:
        if not self.restricted:
            return "全部聊天"
        return "、".join(s.name or s.username for s in self.sessions)

    def to_dict(self) -> dict[str, Any]:
        return {"sessions": [{"username": s.username, "name": s.name} for s in self.sessions]}

    @classmethod
    def from_dict(cls, data: Any) -> "Scope":
        sessions: list[ScopeSession] = []
        seen: set[str] = set()
        items = data.get("sessions") if isinstance(data, dict) else None
        for item in items if isinstance(items, list) else []:
            if isinstance(item, str):
                username, name = item.strip(), ""
            elif isinstance(item, dict):
                username, name = str(item.get("username") or "").strip(), str(item.get("name") or "").strip()
            else:
                continue
            if username and username not in seen:
                seen.add(username)
                sessions.append(ScopeSession(username, name))
        return cls(sessions[:20])


@dataclass
class ExposedTool:
    spec: ToolSpec
    # Schema shown to the model (pinned params removed).
    schema: dict[str, Any]
    single_param: Optional[str] = None
    multi_param: Optional[str] = None
    ref_param: Optional[str] = None


def session_params(schema: dict[str, Any]) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Names of the (single conversation, conversation list, message ref) arguments, if any."""

    properties = (schema or {}).get("properties") or {}
    single = next((p for p in SINGLE_SESSION_PARAMS if p in properties and (properties[p] or {}).get("type", "string") == "string"), None)
    multi = next((p for p in MULTI_SESSION_PARAMS if p in properties and (properties[p] or {}).get("type") == "array"), None)
    ref = next((p for p in REF_PARAMS if p in properties), None)
    return single, multi, ref


def expose_tools(specs: list[ToolSpec], scope: Scope) -> list[ExposedTool]:
    exposed: list[ExposedTool] = []
    for spec in specs:
        if not spec.read_only:
            # The assistant only reads; state-changing tools stay MCP-only.
            continue
        schema = copy.deepcopy(spec.input_schema or {"type": "object", "properties": {}})
        properties = schema.setdefault("properties", {})
        for name in PINNED_CONTEXT_PARAMS:
            properties.pop(name, None)
        if isinstance(schema.get("required"), list):
            schema["required"] = [r for r in schema["required"] if r not in PINNED_CONTEXT_PARAMS]
        single, multi, ref = session_params(schema)
        if scope.restricted:
            if not (single or multi or ref):
                continue
            allowed = ", ".join(f"{s.username} ({s.name})" if s.name else s.username for s in scope.sessions)
            if single:
                prop = properties[single]
                prop["description"] = (str(prop.get("description") or "") + f" Limited to: {allowed}.").strip()
                if len(scope.sessions) == 1:
                    # Pinned server-side; the model need not pass it.
                    schema["required"] = [r for r in schema.get("required") or [] if r != single]
            if multi:
                prop = properties[multi]
                prop["description"] = (str(prop.get("description") or "") + f" Limited to: {allowed}.").strip()
                schema["required"] = [r for r in schema.get("required") or [] if r != multi]
            if ref:
                prop = properties[ref]
                prop["description"] = (str(prop.get("description") or "") + " Only messages from this question's conversations.").strip()
        exposed.append(ExposedTool(spec=spec, schema=schema, single_param=single, multi_param=multi, ref_param=ref))
    return exposed


class ScopeViolation(Exception):
    pass


def _ref_session(value: Any) -> str:
    text = str(value or "").strip()
    match = MESSAGE_REF_RE.search(text)
    if match:
        return match.group(1)
    session = text.split("|", 1)[0] if "|" in text else ""
    return session.strip().lstrip("[").removeprefix("msg:").strip()


def enforce_arguments(tool: ExposedTool, arguments: dict[str, Any], scope: Scope) -> dict[str, Any]:
    """Arguments to actually run with; raises ScopeViolation with a model-facing message."""

    args = {k: v for k, v in (arguments or {}).items() if k not in PINNED_CONTEXT_PARAMS}
    if not scope.restricted:
        return args
    allowed = scope.usernames
    listing = ", ".join(allowed)
    if tool.ref_param and args.get(tool.ref_param):
        session = _ref_session(args[tool.ref_param])
        if not scope.allows(session):
            raise ScopeViolation(
                "That message belongs to a conversation outside this question's scope. "
                f"Only messages from {listing} can be read."
            )
    if tool.single_param:
        value = args.get(tool.single_param)
        if isinstance(value, str) and value.strip():
            resolved = scope.resolve(value)
            if resolved is None:
                raise ScopeViolation(
                    f"`{value}` is outside the conversations this question is limited to. "
                    f"Pass `{tool.single_param}` as one of these usernames: {listing}."
                )
            args[tool.single_param] = resolved
        elif len(allowed) == 1:
            args[tool.single_param] = allowed[0]
        elif not tool.multi_param and not (tool.ref_param and args.get(tool.ref_param)):
            raise ScopeViolation(
                f"This question is limited to several conversations; pass `{tool.single_param}` "
                f"as one of: {listing} (call the tool once per conversation)."
            )
    if tool.multi_param:
        raw = args.get(tool.multi_param)
        values = [str(v).strip() for v in raw] if isinstance(raw, list) else []
        resolved = [scope.resolve(v) for v in values]
        kept = [r for r in resolved if r]
        outside = [v for v, r in zip(values, resolved) if v and not r]
        if outside and not kept:
            raise ScopeViolation(
                f"{', '.join(outside)} is outside this question's conversations. Use: {listing}."
            )
        if not tool.single_param or not args.get(tool.single_param):
            args[tool.multi_param] = list(dict.fromkeys(kept)) or list(allowed)
    return args


def filter_result_text(text: str, scope: Scope) -> tuple[str, int]:
    """Drop lines that cite messages from conversations outside the scope."""

    if not scope.restricted:
        return text, 0
    kept: list[str] = []
    removed = 0
    for line in str(text or "").splitlines():
        sessions = {m.group(1) for m in MESSAGE_REF_RE.finditer(line)}
        if sessions and not all(scope.allows(s) for s in sessions):
            removed += 1
            continue
        kept.append(line)
    if removed:
        kept.append(f"({removed} item(s) outside this question's conversations were removed.)")
    return "\n".join(kept), removed
