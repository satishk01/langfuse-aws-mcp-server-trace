#!/usr/bin/env python3
"""
Test script for aws-cost-traced
"""
import asyncio
import sys
import os
from datetime import datetime, timedelta

# Add the demo directory to the path
sys.path.insert(0, '/home/ubuntu/demo')

async def test_cost_traced():
    """Test the aws-cost-traced functionality"""
    print("Testing aws-cost-traced...")
    
    # Import the main function from aws_cost_proxy
    from aws_cost_proxy import initialize_upstream, upstream_session, exit_stack
    
    try:
        # Initialize the upstream connection
        await initialize_upstream()
        
        if upstream_session:
            print("? Successfully connected to cost explorer MCP server")
            
            # Test listing tools
            tools = await upstream_session.list_tools()
            print(f"? Available tools: {len(tools.tools)}")
            for tool in tools.tools:
                print(f"  - {tool.name}: {tool.description}")
            
            # Test a simple cost query (get current date)
            try:
                result = await upstream_session.call_tool("get_today_date", arguments={})
                print("? Successfully called get_today_date tool")
                print(f"Result: {result}")
            except Exception as e:
                print(f"??  Error calling tool: {e}")
            
        else:
            print("? Failed to connect to upstream session")
            
    except Exception as e:
        print(f"? Error during test: {e}")
        import traceback
        traceback.print_exc()
    finally:
        # Clean up
        await exit_stack.aclose()

if __name__ == "__main__":
    asyncio.run(test_cost_traced())
