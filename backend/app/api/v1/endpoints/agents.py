from fastapi import APIRouter, HTTPException, Query, status

from app.schemas.analytics import AgentAnalyticsResponse, AnalyticsRange
from app.services.agent_analytics import AgentAnalyticsNotFoundError, AgentAnalyticsService

router = APIRouter()


@router.get("/{agent_id}/analytics", response_model=AgentAnalyticsResponse)
async def get_agent_analytics(
    agent_id: str,
    range: AnalyticsRange = Query(default="30d"),
) -> AgentAnalyticsResponse:
    service = AgentAnalyticsService()

    try:
        return service.get_agent_analytics(agent_id=agent_id, range_key=range)
    except AgentAnalyticsNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
