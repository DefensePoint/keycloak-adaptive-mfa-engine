"""Keycloak user ids as the engine stores and compares them.

A user id is an opaque, case-sensitive string, stored and compared exactly as
Keycloak sends it. Users created in Keycloak have a UUID; users that come from
a user storage federation provider have an id of the form
`f:<component-id>:<username>`, and a custom provider may use another shape.

Two kinds of id are refused before they reach the database or Redis, because
the stores would not treat them as the id Keycloak sent:

- an id with a control character or an unpaired surrogate: PostgreSQL cannot
  store a NUL or an unpaired surrogate, and a line break would split a log line;
- an id that starts or ends with whitespace: SQL Server ignores trailing
  spaces when it compares strings, so `alice ` would read the history of
  `alice` while their Redis keys stay apart.
"""

import unicodedata

# Fits a federated id: "f:" + a 36-character component id + ":" + a username.
USER_ID_MAX_LENGTH = 255


def validate_user_id(value: str | None) -> str | None:
    """Return the id unchanged, or raise ValueError if it cannot be stored and
    matched exactly as sent. None (an event without a user) is passed through.
    """
    if value is None:
        return None
    # SQL Server counts the column's 255 in UTF-16 code units, PostgreSQL in
    # characters. A character outside the Basic Multilingual Plane takes two
    # units, so the stricter count is the one that fits both.
    if len(value.encode("utf-16-le", "surrogatepass")) // 2 > USER_ID_MAX_LENGTH:
        raise ValueError(
            f"user_id is longer than {USER_ID_MAX_LENGTH} UTF-16 code units"
        )
    if any(unicodedata.category(char) in ("Cc", "Cs") for char in value):
        raise ValueError("user_id contains a control character or unpaired surrogate")
    if value != value.strip():
        raise ValueError("user_id starts or ends with whitespace")
    return value
