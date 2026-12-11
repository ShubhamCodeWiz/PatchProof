from pydantic import BaseModel, Field


class SpecPlan(BaseModel):
    title: str
    summary: str
    changes: list[str]
    verification: list[str]
    assumptions: list[str] = Field(default_factory=list)
