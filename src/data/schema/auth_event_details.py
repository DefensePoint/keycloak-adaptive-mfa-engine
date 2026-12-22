from pydantic import BaseModel, Field, field_validator

from src.utils.validation.user_id import USER_ID_MAX_LENGTH, validate_user_id


class AuthEventDetails(BaseModel):
    user_id: str | None = Field(None, max_length=USER_ID_MAX_LENGTH)
    user_email: str | None = None
    username: str | None = None
    event_timestamp: int
    error: str | None = None
    auth_context_hash: str

    @field_validator("user_id")
    def check_user_id(cls, v: str | None) -> str | None:
        """As on /decision, so an event is stored under the id its decision used."""
        return validate_user_id(v)
