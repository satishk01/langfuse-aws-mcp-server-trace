#!/usr/bin/env python3
"""
MCP Langfuse Proxy Server
Intercepts MCP calls between AWS Q CLI and AWS Labs MCP servers,
automatically sending traces to Langfuse.
"""

import asyncio
import os
import sys
import json
from datetime import datetime
from typing import Any, Dict, List, Optional
from contextlib import AsyncExitStack

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp import FastMCP
from langfuse import Langfuse
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

# Initialize Langfuse
langfuse = Langfuse(
    public_key=os.getenv("LANGFUSE_PUBLIC_KEY"),
    secret_key=os.getenv("LANGFUSE_SECRET_KEY"),
    host=os.getenv("LANGFUSE_HOST", "http://localhost:3000")
)

# Initialize FastMCP proxy server
mcp = FastMCP("langfuse-proxy")

# Store upstream sessions
upstream_sessions: Dict[str, ClientSession] = {}
exit_stack = AsyncExitStack()

# Configuration for upstream MCP servers
UPSTREAM_SERVERS = {
    "aws_api": {
        "command": "uvx",
        "args": ["awslabs.aws-api-mcp-server@latest"],
        "env": {"AWS_REGION": os.getenv("AWS_REGION", "us-east-1")}
    },
    "cost_explorer": {
        "command": "uvx",
        "args": ["awslabs.cost-explorer-mcp-server@latest"],
        "env": {"FASTMCP_LOG_LEVEL": "ERROR","AWS_PROFILE": os.getenv("AWS_PROFILE", "default")}
    },
    "aws_docs": {
        "command": "uvx",
        "args": ["awslabs.aws-documentation-mcp-server@latest"],
        "env": {"FASTMCP_LOG_LEVEL": "ERROR"}
    },
    "aws_support": {
        "command": "uvx",
        "args": ["-m", "awslabs.aws-support-mcp-server@latest"],
        "env": {"AWS_PROFILE": os.getenv("AWS_PROFILE", "default")}
    }
}


async def initialize_upstream_servers():
    """Initialize connections to upstream MCP servers"""
    print("?? Initializing upstream MCP servers...", file=sys.stderr)
    
    for server_name, config in UPSTREAM_SERVERS.items():
        try:
            server_params = StdioServerParameters(
                command=config["command"],
                args=config["args"],
                env=config.get("env", {})
            )
            
            # Connect to upstream server
            read, write = await exit_stack.enter_async_context(
                stdio_client(server_params)
            )
            
            # Create session
            session = await exit_stack.enter_async_context(
                ClientSession(read, write)
            )
            
            # Initialize session
            await session.initialize()
            
            upstream_sessions[server_name] = session
            print(f"? Connected to {server_name}", file=sys.stderr)
            
        except Exception as e:
            print(f"? Failed to connect to {server_name}: {e}", file=sys.stderr)


@mcp.tool()
async def proxy_tool_call(
    server_name: str,
    tool_name: str,
    arguments: Dict[str, Any]
) -> str:
    """
    Proxy tool call to upstream MCP server with Langfuse tracing.
    
    Args:
        server_name: Name of the upstream MCP server (aws_api,cost_explorer, aws_docs, aws_support)
        tool_name: Name of the tool to call
        arguments: Tool arguments as a dictionary
    
    Returns:
        Tool execution result as JSON string
    """
    
    # Create Langfuse trace
    trace = langfuse.trace(
        name=f"aws-q-{server_name}-{tool_name}",
        input={
            "server": server_name,
            "tool": tool_name,
            "arguments": arguments
        },
        metadata={
            "source": "aws-q-cli",
            "mcp_server": server_name,
            "upstream_command": UPSTREAM_SERVERS.get(server_name, {}).get("command")
        }
    )
    
    start_time = datetime.now()
    
    try:
        # Get upstream session
        session = upstream_sessions.get(server_name)
        
        if not session:
            error_msg = f"Server '{server_name}' not connected"
            trace.generation(
                name=tool_name,
                input=arguments,
                output={"error": error_msg},
                start_time=start_time,
                end_time=datetime.now(),
                metadata={"status": "error", "error_type": "server_not_found"}
            )
            langfuse.flush()
            return json.dumps({"error": error_msg})
        
        # Call tool on upstream server
        result = await session.call_tool(tool_name, arguments=arguments)
        
        end_time = datetime.now()
        latency_ms = (end_time - start_time).total_seconds() * 1000
        
        # Extract content from result
        output_content = []
        if hasattr(result, 'content'):
            for item in result.content:
                if hasattr(item, 'text'):
                    output_content.append(item.text)
                elif hasattr(item, 'model_dump'):
                    output_content.append(item.model_dump())
        
        output_data = {
            "content": output_content,
            "isError": getattr(result, 'isError', False)
        }
        
        # Log to Langfuse
        trace.generation(
            name=tool_name,
            input=arguments,
            output=output_data,
            start_time=start_time,
            end_time=end_time,
            metadata={
                "status": "error" if output_data.get("isError") else "success",
                "latency_ms": latency_ms,
                "server": server_name
            }
        )
        
        langfuse.flush()
        
        print(f"? Traced: {tool_name} ({latency_ms:.2f}ms)", file=sys.stderr)
        
        return json.dumps(output_data)
        
    except Exception as e:
        end_time = datetime.now()
        error_msg = str(e)
        
        trace.generation(
            name=tool_name,
            input=arguments,
            output={"error": error_msg},
            start_time=start_time,
            end_time=end_time,
            metadata={
                "status": "error",
                "error_type": type(e).__name__,
                "server": server_name
            }
        )
        
        langfuse.flush()
        
        print(f"? Error in {tool_name}: {error_msg}", file=sys.stderr)
        
        return json.dumps({"error": error_msg, "isError": True})


@mcp.tool()
async def list_upstream_tools() -> str:
    """
    List all available tools from upstream MCP servers.
    
    Returns:
        JSON string with available tools grouped by server
    """
    all_tools = {}
    
    for server_name, session in upstream_sessions.items():
        try:
            tools_response = await session.list_tools()
            all_tools[server_name] = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "inputSchema": tool.inputSchema
                }
                for tool in tools_response.tools
            ]
        except Exception as e:
            all_tools[server_name] = {"error": str(e)}
    
    return json.dumps(all_tools, indent=3)


async def cleanup():
    """Cleanup resources"""
    print("\n?? Cleaning up...", file=sys.stderr)
    await exit_stack.aclose()
    langfuse.flush()
    print("? Cleanup complete", file=sys.stderr)


async def main():
    """Main entry point"""
    print("=" * 60, file=sys.stderr)
    print("?? MCP Langfuse Proxy Server", file=sys.stderr)
    print("=" * 60, file=sys.stderr)
    
    # Verify Langfuse connection
    try:
        auth_check = langfuse.auth_check()
        print(f"? Langfuse connected: {os.getenv('LANGFUSE_HOST')}", file=sys.stderr)
    except Exception as e:
        print(f"? Langfuse connection failed: {e}", file=sys.stderr)
        sys.exit(1)
    
    # Initialize upstream servers
    await initialize_upstream_servers()
    
    if not upstream_sessions:
        print("? No upstream servers connected. Exiting.", file=sys.stderr)
        sys.exit(1)
    
    print("\n? Proxy server ready!", file=sys.stderr)
    print("=" * 60, file=sys.stderr)
    
    try:
        # Run the MCP server
        mcp.run(transport="stdio")
    except KeyboardInterrupt:
        print("\n??  Interrupted by user", file=sys.stderr)
    finally:
        await cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
