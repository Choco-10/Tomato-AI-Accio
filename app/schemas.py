from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str
    messages: list[dict[str, Any]]
    stream: bool = False
    temperature: float = 0
    max_tokens: int | None = Field(default=None, gt=0)
    tools: list[dict[str, Any]] | None = None
    tool_choice: Any = None
    response_format: dict[str, Any] | None = None


class EvalTeamRequest(BaseModel):
    rpm: int = Field(default=60, gt=0, le=10000)
    budget_inr: float = Field(default=0, ge=0)
    blocked_topics: list[str] = Field(default_factory=list)


class TeamCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    rpm: int = Field(default=60, gt=0, le=10000)
    budget_inr: float = Field(default=0, ge=0)
    token_budget: int = Field(default=0, ge=0)
    blocked_topics: list[str] = Field(default_factory=list)
    routing_policy: Literal["cheapest", "fastest", "best_quality"] = "cheapest"


class TeamUpdateRequest(BaseModel):
    rpm: int | None = Field(default=None, gt=0, le=10000)
    budget_inr: float | None = Field(default=None, ge=0)
    token_budget: int | None = Field(default=None, ge=0)
    blocked_topics: list[str] | None = None
    routing_policy: Literal["cheapest", "fastest", "best_quality"] | None = None
    active: bool | None = None


class PromptCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1)


class EvalDatasetRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    examples: list[dict[str, Any]] = Field(min_length=1)


class EvalRunRequest(BaseModel):
    prompt_name: str
    dataset_id: str
    models: list[str] = Field(default_factory=lambda: ["groq", "openrouter"], min_length=2)


class RefundRequest(BaseModel):
    customer_message: str = Field(min_length=1, max_length=4000)
