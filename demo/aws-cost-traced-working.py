#!/usr/bin/env python3
import asyncio
import os
import sys
from contextlib import AsyncExitStack
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp import FastMCP
from langfuse import Langfuse
from dotenv import load_dotenv

load_dotenv()

# Initialize Langfuse
try:
    langfuse = Langfuse(
        public_key=os.getenv("LANGFUSE_PUBLIC_KEY"),
        secret_key=os.getenv("LANGFUSE_SECRET_KEY"),
        host=os.getenv("LANGFUSE_HOST")
    )
    langfuse.auth_check()
    print(f"? Langfuse connected: {os.getenv('LANGFUSE_HOST')}", file=sys.stderr)
except Exception as e:
    print(f"?? Langfuse disabled: {e}", file=sys.stderr)
    langfuse = None

mcp = FastMCP("aws-cost-traced")

def trace_call(tool_name, kwargs, result, error=None):
    if not langfuse:
        return
    
    try:
        langfuse.create_event(
            name=f"aws-cost-{tool_name}",
            input=kwargs,
            output=result if not error else {"error": str(error)},
            metadata={
                "source": "aws-q-cli", 
                "tool": tool_name,
                "status": "error" if error else "success"
            }
        )
        langfuse.flush()
        print(f"?? Traced: {tool_name}", file=sys.stderr)
    except Exception as e:
        print(f"?? Trace failed: {e}", file=sys.stderr)

async def call_upstream_tool(tool_name, arguments):
    """Call the upstream tool and return the result"""
    exit_stack = AsyncExitStack()
    
    try:
        server_params = StdioServerParameters(
            command="uvx",
            args=["awslabs.cost-explorer-mcp-server@latest"],
            env={"AWS_PROFILE": os.getenv("AWS_PROFILE", "default")}
        )
        
        read, write = await exit_stack.enter_async_context(stdio_client(server_params))
        session = await exit_stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        
        result = await session.call_tool(tool_name, arguments=arguments)
        
        if result.content and len(result.content) > 0:
            output = result.content[0].text
            trace_call(tool_name, arguments, output)
            return output
        else:
            error_msg = "No content returned from upstream server"
            trace_call(tool_name, arguments, None, error_msg)
            return f"Error: {error_msg}"
            
    except Exception as e:
        error_msg = str(e)
        trace_call(tool_name, arguments, None, error_msg)
        return f"Error: {error_msg}"
    finally:
        await exit_stack.aclose()

@mcp.tool()
async def get_today_date() -> str:
    """Get today's date"""
    return await call_upstream_tool("get_today_date", {})

@mcp.tool()
async def get_cost_and_usage(date_range: dict, granularity: str = "MONTHLY", group_by: str = "SERVICE", filter_expression: dict = None, metric: str = "UnblendedCost") -> str:
    """Get AWS cost and usage data"""
    args = {"date_range": date_range, "granularity": granularity, "group_by": group_by, "metric": metric}
    if filter_expression:
        args["filter_expression"] = filter_expression
    
    return await call_upstream_tool("get_cost_and_usage", args)

def main():
    print("? Proxy ready with Langfuse tracing!", file=sys.stderr)
    mcp.run(transport="stdio")

if __name__ == "__main__":
    main()
