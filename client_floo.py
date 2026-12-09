#!/usr/bin/env python
"""
client_floo.py

This file implements an MCP client that connects to Floo, a remote MCP
server, using Streamable HTTP transport.

Floo - build and run production web apps with your agent: hosting, Postgres,
auth, scheduled jobs and storage, managed through MCP. Its MCP server is
live at https://api.getfloo.com/mcp and authenticates with a Floo API key
sent as an Authorization: Bearer header (the FLOO_KEY environment variable).

It is modeled on client_sse.py: it uses Google's Gemini SDK for AI model
integration, lists Floo's tools on connect, and lets Gemini call those tools
(for example list_apps, create_app, plan_deploy, get_logs, set_env_var)
to answer a user query.

Usage:
    export FLOO_KEY=<your Floo API key>
    export GEMINI_API_KEY=<your Gemini API key>
    python client_floo.py
    # or: python client_floo.py https://api.getfloo.com/mcp
"""

import asyncio
import os
import sys
from typing import Optional

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from google import genai
from google.genai import types
from google.genai.types import Tool, FunctionDeclaration

from dotenv import load_dotenv

load_dotenv()

FLOO_MCP_URL = "https://api.getfloo.com/mcp"


class MCPClient:
    def __init__(self):
        self.session: Optional[ClientSession] = None
        self._streams_context = None
        self._session_context = None

        gemini_api_key = os.getenv("GEMINI_API_KEY")
        if not gemini_api_key:
            raise ValueError("GEMINI_API_KEY not found. Please add it to your .env file.")
        self.genai_client = genai.Client(api_key=gemini_api_key)

    async def connect_to_floo(self, server_url: str = FLOO_MCP_URL):
        """Connect to Floo's remote MCP server over Streamable HTTP."""
        floo_key = os.getenv("FLOO_KEY")
        if not floo_key:
            raise ValueError("FLOO_KEY not found. Please add it to your .env file.")

        headers = {"Authorization": f"Bearer {floo_key}"}
        self._streams_context = streamablehttp_client(url=server_url, headers=headers)
        read_stream, write_stream, _ = await self._streams_context.__aenter__()

        self._session_context = ClientSession(read_stream, write_stream)
        self.session: ClientSession = await self._session_context.__aenter__()
        await self.session.initialize()

        print("Initialized Floo client...")
        print("Listing tools...")
        response = await self.session.list_tools()
        tools = response.tools
        print("\nConnected to Floo with tools:", [tool.name for tool in tools])
        self.function_declarations = convert_mcp_tools_to_gemini(tools)

    async def cleanup(self):
        if self._session_context:
            await self._session_context.__aexit__(None, None, None)
        if self._streams_context:
            await self._streams_context.__aexit__(None, None, None)

    async def process_query(self, query: str) -> str:
        user_prompt_content = types.Content(
            role='user',
            parts=[types.Part.from_text(text=query)]
        )
        response = self.genai_client.models.generate_content(
            model='gemini-2.0-flash-001',
            contents=[user_prompt_content],
            config=types.GenerateContentConfig(tools=self.function_declarations),
        )
        final_text = []
        for candidate in response.candidates:
            if candidate.content.parts:
                for part in candidate.content.parts:
                    if part.function_call:
                        tool_name = part.function_call.name
                        tool_args = part.function_call.args
                        print(f"\n[Gemini requested tool call: {tool_name} with args {tool_args}]")
                        try:
                            result = await self.session.call_tool(tool_name, tool_args)
                            function_response = {"result": result.content}
                        except Exception as e:
                            function_response = {"error": str(e)}
                        function_response_part = types.Part.from_function_response(
                            name=tool_name,
                            response=function_response
                        )
                        function_response_content = types.Content(
                            role='tool',
                            parts=[function_response_part]
                        )
                        response = self.genai_client.models.generate_content(
                            model='gemini-2.0-flash-001',
                            contents=[user_prompt_content, part, function_response_content],
                            config=types.GenerateContentConfig(tools=self.function_declarations),
                        )
                        final_text.append(response.candidates[0].content.parts[0].text)
                    else:
                        final_text.append(part.text)
        return "\n".join(final_text)

    async def chat_loop(self):
        print("\nMCP Client Started! Type 'quit' to exit.")
        print("Try: 'List my Floo apps' or 'Show the recent logs for my app'")
        while True:
            query = input("\nQuery: ").strip()
            if query.lower() == 'quit':
                break
            response = await self.process_query(query)
            print("\n" + response)


def clean_schema(schema):
    if isinstance(schema, dict):
        schema.pop("title", None)
        if "properties" in schema and isinstance(schema["properties"], dict):
            for key in schema["properties"]:
                schema["properties"][key] = clean_schema(schema["properties"][key])
    return schema


def convert_mcp_tools_to_gemini(mcp_tools):
    gemini_tools = []
    for tool in mcp_tools:
        parameters = clean_schema(tool.inputSchema)
        function_declaration = FunctionDeclaration(
            name=tool.name,
            description=tool.description,
            parameters=parameters
        )
        gemini_tools.append(Tool(function_declarations=[function_declaration]))
    return gemini_tools


async def main():
    server_url = sys.argv[1] if len(sys.argv) > 1 else FLOO_MCP_URL
    client = MCPClient()
    try:
        await client.connect_to_floo(server_url)
        await client.chat_loop()
    finally:
        await client.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
