"""The LLM "brain" and its sub-agents.

Backends:
  claude-cli  Runs the `claude` CLI in headless mode (`claude -p`). It uses whatever
              account you're logged into in WSL, so it spends your Claude plan's
              limits instead of paid API credits. This is the default.
  anthropic   Calls the Messages API with ANTHROPIC_API_KEY.
  none        No LLM. The bot still works with commands and the rule-based parser.

Sub-agents are just named system prompts in `lifeagent/agents/*.md`. `run_many` fans
several out in parallel, which is how the agent keeps itself (and your plan) busy.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path

import httpx

from .config import Settings

log = logging.getLogger(__name__)
AGENTS_DIR = Path(__file__).parent / "agents"


class BrainError(RuntimeError):
    pass


def load_agent(name: str) -> str:
    path = AGENTS_DIR / f"{name}.md"
    if not path.exists():
        raise BrainError(f"unknown agent {name!r}")
    return path.read_text(encoding="utf-8")


def extract_json(text: str):
    """Pull the first JSON object/array out of a model reply (tolerates ```json fences)."""
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1)
    start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start < 0:
        raise ValueError("no JSON in reply")
    return json.JSONDecoder().raw_decode(text[start:])[0]


class Brain:
    def __init__(self, settings: Settings):
        self.s = settings
        # Keep a lid on concurrent CLI processes so a burst doesn't trip rate limits.
        self._sem = asyncio.Semaphore(3)

    @property
    def enabled(self) -> bool:
        if self.s.llm_backend == "anthropic":
            return bool(self.s.anthropic_api_key)
        return self.s.llm_backend == "claude-cli"

    async def complete(self, system: str, prompt: str) -> str:
        async with self._sem:
            if self.s.llm_backend == "claude-cli":
                return await self._claude_cli(system, prompt)
            if self.s.llm_backend == "anthropic":
                return await self._anthropic(system, prompt)
            raise BrainError("LLM disabled (LIFEAGENT_LLM=none)")

    async def run_agent(self, name: str, prompt: str) -> str:
        return await self.complete(load_agent(name), prompt)

    async def run_many(self, jobs: list[tuple[str, str]]) -> list[str | BaseException]:
        """Run several sub-agents concurrently. Failures come back as exceptions, not raised."""
        return await asyncio.gather(*(self.run_agent(n, p) for n, p in jobs), return_exceptions=True)

    async def _claude_cli(self, system: str, prompt: str) -> str:
        cmd = [
            self.s.claude_bin, "-p",
            "--output-format", "json",
            "--model", self.s.llm_model,
            "--system-prompt", system,
            "--tools", "",  # pure reasoning, no file/shell access
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as e:
            raise BrainError(f"`{self.s.claude_bin}` not found. Install Claude Code in WSL and log in.") from e
        try:
            out, err = await asyncio.wait_for(proc.communicate(prompt.encode()), self.s.llm_timeout)
        except asyncio.TimeoutError as e:
            proc.kill()
            raise BrainError("claude CLI timed out") from e
        if proc.returncode != 0:
            raise BrainError(f"claude CLI failed: {err.decode(errors='replace')[:300]}")
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            return out.decode(errors="replace").strip()
        if data.get("is_error"):
            raise BrainError(f"claude CLI error: {str(data.get('result'))[:300]}")
        return str(data.get("result", "")).strip()

    async def _anthropic(self, system: str, prompt: str) -> str:
        model = self.s.llm_model
        if model in ("sonnet", "opus", "haiku"):
            model = {"sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5", "haiku": "claude-haiku-5-5"}[model]
        async with httpx.AsyncClient(timeout=self.s.llm_timeout) as client:
            r = await client.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": self.s.anthropic_api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": model,
                    "max_tokens": 2048,
                    "system": system,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
        if r.status_code != 200:
            raise BrainError(f"Anthropic API {r.status_code}: {r.text[:300]}")
        return "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text").strip()
