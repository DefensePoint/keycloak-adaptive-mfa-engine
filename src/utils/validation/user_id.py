"""Keycloak user ids as the engine stores and compares them.

A user id is an opaque, case-sensitive string, stored and compared exactly as
Keycloak sends it. Users created in Keycloak have a UUID; users that come from
a user storage federation provider have an id of the form
`f:<component-id>:<username>`, and a custom provider may use another shape.
"""

# Fits a federated id: "f:" + a 36-character component id + ":" + a username.
USER_ID_MAX_LENGTH = 255
