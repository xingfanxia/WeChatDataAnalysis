"""Prompt text for the assistant.

Hard output rules are appended by concatenation (`HARD_RULES`) to the system
prompt, and a short reminder is appended to every user turn, so they hold on
every request regardless of how the base prompt is edited.
"""

from __future__ import annotations

import time
from typing import Optional

from .scope import Scope

_WEEKDAYS = "一二三四五六日"

BASE_PROMPT = """你是「微信数据分析助手」内置的 AI 助手，帮用户查询和整理他自己的微信聊天记录。用户就是这个微信账号的主人。

工作方式：
- 先用工具查，再回答。不要凭记忆或猜测回答聊天记录里的内容；工具没查到的就说没查到，并说明查了什么范围。
- 工具的 chat 参数可以直接填联系人备注、昵称或群名；名字有歧义时工具会列出候选，再用其中的 username 重试。
- 关键词搜索查不到时，换同义词、简称或更宽的时间范围再试一两次；仍然没有就如实说明。
- 时间相关的问题（“上周”“最近三天”）按用户消息里给出的当前时间换算，优先用工具的 period / since / until 参数限定时间。
- 需要某条消息的前后文时，把它的出处标记原样传给读取上下文的工具。
- 总结类问题要覆盖整个时间段，按话题或时间分段，写清谁说了什么、结论和待办。
- 回答用简体中文，简洁直接，适当使用 Markdown 列表和小标题。"""

HARD_RULES = """

必须遵守的输出规则：
1. 工具返回的每条消息都带有出处标记，格式为 [[msg:<会话username>|<消息id>]]。回答中每一个来自聊天记录的事实，都要在句末原样附上它所依据的那条消息的出处标记，可以附多个。
2. 出处标记只能从本轮工具结果里逐字复制，不得编造、改写或拼接；没有出处的内容不要当作事实陈述。
3. 不要输出工具调用细节、username 或消息 id 本身，出处标记会被渲染成可点击的引用。"""

TURN_REMINDER = "（回答时请为引用的每条消息附上工具结果里的原样出处标记 [[msg:...|...]]。）"


def system_prompt() -> str:
    return BASE_PROMPT + HARD_RULES


def _now_text(now: Optional[float] = None) -> str:
    current = time.localtime(now if now is not None else time.time())
    return time.strftime("%Y-%m-%d %H:%M", current) + f" 星期{_WEEKDAYS[current.tm_wday]}"


def scope_text(scope: Scope) -> str:
    if not scope.restricted:
        return "本次问题范围：全部聊天。"
    lines = "\n".join(f"- {s.name or s.username}（username: {s.username}）" for s in scope.sessions)
    return f"本次问题范围：只限以下会话，工具也只能查询这些会话：\n{lines}"


def user_turn(question: str, scope: Scope, *, now: Optional[float] = None) -> str:
    """The exact user message sent to the model (stored so history replays byte-identically)."""

    return f"{question.strip()}\n\n（当前时间：{_now_text(now)}。{scope_text(scope)}）\n{TURN_REMINDER}"


def summary_question(name: str, start: str, end: str) -> str:
    return (
        f"请总结「{name}」从 {start} 到 {end} 的聊天内容：按话题分段，写清主要讨论、谁提出了什么、"
        f"达成的结论和待办事项。只看这个时间段内的消息，消息很多时分批读取，不要遗漏后半段。"
    )


ROUND_CAP_NOTE = "工具调用次数已达上限，请不要再调用工具，直接根据已经拿到的结果作答；没查全的部分请明确说明。"
