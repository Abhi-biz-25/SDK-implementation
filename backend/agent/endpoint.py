from dataclasses import asdict
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from helpers.log import get_logger
from pydantic import BaseModel

from agent import run_agents
from agent.models import TargetUnavailable

logger = get_logger(__name__)

router = APIRouter()


class AgentRequest(BaseModel):
    issue: str
    # Where the result goes. None = AGENT_TARGET from the server's config.
    target: Literal["local", "github"] | None = None


@router.post("/agents/run")
async def run(request: AgentRequest):
    try:
        result = await run_agents(request.issue, request.target)
        return JSONResponse(asdict(result))
    except TargetUnavailable as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    except Exception as e:
        logger.exception("Agent run failed")
        return JSONResponse(status_code=500, content={"error": f"Agent run failed: {e}"})
