"""Built-in AI assistant over the user's own chat data (uses agent_api tools).

Modules:
- `settings`: saved providers (Anthropic / OpenAI-compatible), keys in a 0600 file.
- `llm`: provider clients behind one streaming interface (injectable for tests).
- `agent`: the tool loop — model calls registry tools, results go back, answer streams out.
- `scope`, `citations`, `prompts`: code-enforced scope, citation validation, prompt text.
- `store`: sqlite for conversations, tasks and task runs.
- `service`: chat runs (SSE + cancel) and the task scheduler.

Everything lives under `<output dir>/ai/` (see docs/fork/ai-assistant.md).
"""
