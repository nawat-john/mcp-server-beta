"""The only agent with mcp-ops in its allow-list (config/agents.yaml: can_write: true).

It has no prompts of its own - core.orchestrator.Orchestrator.execute_action
drives it directly, tool by tool, only after core.approval has confirmed a
human signed off (design doc section 9.4). Keep it that way: this agent must
never run inside an open-ended LLM reasoning loop where a prompt-injected
instruction from another agent's evidence could reach it.
"""
