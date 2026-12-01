"""Run with: python -m lifeagent"""

import asyncio
import logging

from . import frontends
from .config import Settings
from .core import Agent


async def amain() -> None:
    settings = Settings.from_env()
    agent = Agent(settings)
    await agent.start_plugins()
    running = []
    for name in settings.frontends:
        fe = frontends.get(name)(settings)
        await fe.start(agent)
        running.append(fe)
    if not running:
        raise SystemExit("No front end configured. Set LIFEAGENT_FRONTENDS=telegram and/or discord.")
    logging.info("lifeagent up: front ends=%s, llm=%s, plugins=%s, tz=%s",
                 ",".join(settings.frontends), settings.llm_backend,
                 ",".join(p.name for p in agent.plugins.plugins) or "none", settings.tz.key)
    try:
        await agent.run_background()
    finally:
        await agent.stop_plugins()
        for fe in running:
            try:
                await fe.stop()
            except Exception:
                logging.exception("stopping %s failed", fe.name)


def main() -> None:
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        asyncio.run(amain())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
