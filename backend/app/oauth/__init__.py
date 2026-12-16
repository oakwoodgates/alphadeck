"""Our own OAuth 2.1 sign-in for the hosted ``/mcp`` endpoint (docs/CONNECTORS.md).

* ``store``: the tables as plain SQL functions, with no MCP SDK import, so ``app.auth`` can use it
  anywhere.
* ``provider``: ``AlphaDeckAuthProvider``, the MCP SDK's authorization-server provider over
  ``store``.
* ``server``: the SDK's routes with our own metadata document; ``mount_oauth`` appends them.

A grant belongs to a user, not a tenant; the login door scopes every read to that user's workspace.
"""
