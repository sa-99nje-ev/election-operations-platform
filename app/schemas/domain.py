"""Separate constrained write contracts from backward-compatible response schemas."""
import uuid
from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from app.utils.enums import CONFIG


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ConstituencyCreate(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    region: str = Field(min_length=1, max_length=100)


class ConstituencyResponse(BaseModel):
    id: uuid.UUID
    name: str
    region: str
    model_config = ConfigDict(from_attributes=True)


class BoothCreate(StrictModel):
    booth_code: str = Field(min_length=1, max_length=20, pattern=r"^[A-Z0-9-]+$")
    location: str = Field(min_length=1, max_length=255)
    capacity: int = Field(ge=CONFIG.MIN_BOOTH_CAPACITY, le=CONFIG.MAX_BOOTH_CAPACITY, strict=True)
    constituency_id: uuid.UUID


class BoothResponse(BaseModel):
    id: uuid.UUID
    booth_code: str
    location: str
    capacity: int
    constituency_id: uuid.UUID
    status: str
    model_config = ConfigDict(from_attributes=True)


class CandidateCreate(StrictModel):
    national_id: str = Field(min_length=4, max_length=50, pattern=r"^[A-Za-z0-9-]+$")
    full_name: str = Field(min_length=1, max_length=100)
    party: str = Field(min_length=1, max_length=100)
    constituency_id: uuid.UUID


class CandidatePublic(BaseModel):
    id: uuid.UUID
    full_name: str
    party: str
    constituency_id: uuid.UUID
    model_config = ConfigDict(from_attributes=True)


class CandidateAdmin(CandidatePublic):
    national_id: str
    user_id: uuid.UUID | None


CandidateResponse = CandidateAdmin


class VoterCreate(StrictModel):
    national_id: str = Field(min_length=4, max_length=50, pattern=r"^[A-Za-z0-9-]+$")
    full_name: str = Field(min_length=1, max_length=100)
    dob: date
    constituency_id: uuid.UUID


class VoterResponse(BaseModel):
    id: uuid.UUID
    national_id: str
    full_name: str
    dob: date
    constituency_id: uuid.UUID
    status: str
    model_config = ConfigDict(from_attributes=True)
