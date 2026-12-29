"""Copy prompt_quota.py next to this file. pip install fastmcp uvicorn, then: python3 mcp_server.py  (MCP endpoint: http://127.0.0.1:8000/mcp)"""
import uvicorn
from fastmcp import FastMCP
from prompt_quota import Quota

mcp = FastMCP("lake")
quota = Quota(free=20, per=86400, calls=20)


@mcp.tool()
def lake_temperature(lake: str) -> dict:
    """Water temperature of a lake, from our own probe."""
    return {"lake": lake, "celsius": 6.4}


if __name__ == "__main__":
    uvicorn.run(quota.mcp(mcp), host="127.0.0.1", port=8000)  # the same line with the official SDK
