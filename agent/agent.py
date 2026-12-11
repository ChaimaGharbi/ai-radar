import asyncio
import json
import os
from langfuse.openai import AsyncOpenAI
from mcp.client import Client
from langfuse import get_client, observe

tool_to_client = {}

def to_model_tool(tool) -> dict:
    return {
        "type": "function",
        "function": { 
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.input_schema
        }
    }

async def list_model_tools(client) -> list[dict]:
    resp = await client.list_tools()

    return [to_model_tool(tool) for tool in resp.tools]

@observe()
async def tool_call(name, args):
    return await tool_to_client[name].call_tool(name, args)

    
@observe()
async def main():
    model = AsyncOpenAI(
        api_key=os.environ.get("GROQ_API_KEY"),
        base_url="https://api.groq.com/openai/v1"
    )

    async with Client("http://127.0.0.1:8000/mcp") as github, Client("http://127.0.0.1:8100/mcp") as arxiv:
        
        model_tools = []
        for client in (github, arxiv):
            for tool in await list_model_tools(client):
                name = tool["function"]["name"]
                if name in tool_to_client:
                    raise ValueError(f"tool with same name already stored {name}")
                tool_to_client[name] = client
                model_tools.append(tool)

        messages = [
                {"role": "system", "content": """You answer questions about recent AI releases and papers. Use the tools. 
                Only state what the tool results say, and give the link for every release or paper you mention"""},
                {"role": "user",   "content": """What's the latest release of the MCP Python SDK, 
                and are there new papers about agents in cs.CL in the last 3 days?"""},
            ]
        for step in range(5):
            last = step == 4
            tools = {} if last else {"tools": model_tools}
            if last:
                messages.append({"role": "user", "content": """Anwser now with what you have. No more tools"""})
            response = await model.chat.completions.create(model=os.environ.get("GROQ_MODEL"), messages=messages, **tools)
            message  = response.choices[0].message
            if not message.tool_calls:                        
                print(message.content); return
            messages.append(message)                           
            for call in message.tool_calls:
                args   = json.loads(call.function.arguments)  
                result = await tool_call(call.function.name, args)
                text   = "\n".join(content.text for content in result.content)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": text})
        print("Stopped: used all 5 model calls without a final answer.")

        print(messages)

        

if __name__ == "__main__":
    asyncio.run(main())
    get_client().flush()