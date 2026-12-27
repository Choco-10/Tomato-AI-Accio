import httpx

from app.control_plane_service import app as control_plane_app
from app.gateway_service import app as gateway_app
from app.main import create_app
from app.schemas import EvalRunRequest


async def test_root_redirects_to_admin() -> None:
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/", follow_redirects=False)

    assert response.status_code == 307
    assert response.headers["location"] == "/admin"


def test_gateway_exposes_required_openai_and_eval_hook_paths() -> None:
    paths = gateway_app.openapi()["paths"]

    assert "/v1/chat/completions" in paths
    assert "/api/eval/team" in paths
    assert "/api/eval/providers" in paths


def test_control_plane_exposes_team_prompt_and_dashboard_apis() -> None:
    paths = control_plane_app.openapi()["paths"]

    assert "/api/admin/teams" in paths
    assert "/api/prompts/{name}/versions" in paths
    assert "/api/admin/dashboard" in paths


def test_eval_defaults_to_configured_chat_providers() -> None:
    request = EvalRunRequest(prompt_name="refund", dataset_id="dataset-id")

    assert request.models == ["groq", "openrouter"]
