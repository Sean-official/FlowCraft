"""Shared base for immutable validated command and configuration models."""
from pydantic import BaseModel, ConfigDict


class FrozenModel(BaseModel):

    model_config = ConfigDict(frozen=True, extra='forbid')
