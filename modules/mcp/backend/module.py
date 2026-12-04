"""MCP Server: this instance, driven by any MCP client.

The module is a wrapper. All of the work is in mcp.py, and all of the CAPABILITY
is in the app already: `agent.execute_tool` is the one dispatcher everything
goes through, and this exposes it over a protocol other software can speak.

Free, and bundled with Community: installed and on from the first start. It
was paid and kept out of the public repository until the owner's call on
4 Dec 2026 to give it away, so it is now on the allowlist in
`scripts/export-public.py`.
"""
from mcp import router

def register(registry, module_id):
    # The guide is not registered here: `provides.guide` in module.json points at
    # the file and the loader reads it, which is how every other module does it.
    registry.routes(router, module=module_id)
    registry.system_note(
        "This instance can be driven over MCP by the user's own AI client. If they ask how to "
        "connect Claude Desktop, Claude Code or Cursor, point them at Modules -> MCP Server for "
        "the exact configuration, and tell them the API key is the one from their Settings.",
        module=module_id,
    )
