"""Try the agents on a real request WITHOUT delivering anything: prints the analysis, the diff and the cost.

    .venv/bin/python scripts/poc.py --target local  --workspace /path/to/project "Add a docstring to utils.py"
    .venv/bin/python scripts/poc.py --target github "Fix the typo in README.md"      # reads AGENT_PR_REPO, opens no PR

Needs ANTHROPIC_API_KEY in .env. The github target also needs GITHUB_PERSONAL_ACCESS_TOKEN (read access is enough,
because nothing is pushed).
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parents[1] / "backend")]

from agent import pipeline  # noqa: E402
from agent.changes import unified_diff  # noqa: E402
from agent.models import Delivery, DeliveryContext  # noqa: E402
from agent.workspace import GithubSource, LocalSource  # noqa: E402
from config import settings  # noqa: E402


class DryRunSink:
    """Delivers nothing; keeps the changes so they can be printed."""

    def __init__(self) -> None:
        self.ctx: DeliveryContext | None = None

    async def deliver(self, ctx: DeliveryContext) -> Delivery:
        self.ctx = ctx
        return Delivery(note="dry run: nothing was written or pushed")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("issue")
    ap.add_argument("--target", choices=["local", "github"], default=settings.AGENT_TARGET)
    ap.add_argument("--workspace", type=Path, help="local target: the folder to read (default AGENT_WORKSPACE)")
    args = ap.parse_args()

    source = LocalSource(args.workspace) if args.target == "local" else GithubSource()
    sink = DryRunSink()
    result = await pipeline.run_agents(args.issue, args.target, source=source, sink=sink)

    print(json.dumps({k: v for k, v in result.__dict__.items() if k not in ("proposed_patch",)}, indent=2, default=str))
    if sink.ctx:
        print("\n--- diff that WOULD be delivered ---\n" + unified_diff(sink.ctx.changes))
    print(f"\ncost: ${result.cost_usd:.4f}   turns: {result.turns}")


if __name__ == "__main__":
    asyncio.run(main())
