"""Admin schemas: the copy-paste AI prompt."""

from datetime import datetime

from pydantic import BaseModel, Field


class AiPromptOut(BaseModel):
    prompt: str
    generated_at: datetime
    house_rules: str


class HouseRulesWrite(BaseModel):
    house_rules: str = Field(max_length=15000)
