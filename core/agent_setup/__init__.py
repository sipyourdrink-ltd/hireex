"""Agent setup: a local MCP server that walks a user through first-run setup.

The server (:mod:`core.agent_setup.server`) runs on the user's own machine,
spawned by their coding agent over stdio (or on 127.0.0.1 over HTTP). It
talks to the local Hireex API and the local Ollama server only; see
``docs/agent-setup.md`` for the user-facing guide and
``skills/hireex-setup/SKILL.md`` for the agent instructions.
"""
