from pydantic import BaseModel, Field

from src.utils.validation.user_id import USER_ID_MAX_LENGTH


class AuthEventDetails(BaseModel):
    user_id: str | None = Field(None, max_length=USER_ID_MAX_LENGTH)
    user_email: str | None = None
    username: str | None = None
    event_timestamp: int
    error: str | None = None
    auth_context_hash: str
