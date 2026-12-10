"""Get the server version through a LangGraph tool node.

This is a sanity check of the stack the agent will use: a LangChain tool that calls
the server through ``consortium.api``, executed by LangGraph's ``ToolNode`` in the same
way ``create_agent`` executes a tool call from the model. The tool call is written here
instead of coming from a model, so the check works without a model loaded.
"""

from langchain.messages import AIMessage
from langchain.tools import BaseTool, tool
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode

from consortium.api.exceptions import ConsortiumAPIError
from consortium.api.rest import RestAPI
from consortium.harness.config import ServerConfig
from consortium.harness.exceptions import ServerRequestError

SERVER_VERSION_TOOL = "server_version"


def build_server_tools(server: ServerConfig) -> list[BaseTool]:
    """Return the tools that read from the configured Consortium server."""

    @tool(SERVER_VERSION_TOOL)
    async def server_version() -> str:
        """Return the Consortium server's version and release codename."""
        rest_api = RestAPI(
            username=server.username,
            password=server.password,
            remote_host=server.remote_host,
            remote_port=server.remote_port,
        )
        try:
            await rest_api.connect()
            release = await rest_api.get_server_release()
        finally:
            await rest_api.disconnect()
        return f"{release.version} ({release.codename})"

    return [server_version]


def build_tool_graph(tools: list[BaseTool]) -> CompiledStateGraph:
    """A graph that runs the tool calls in its last message and stops."""
    graph = StateGraph(MessagesState)
    graph.add_node("tools", ToolNode(tools))
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    return graph.compile()


async def fetch_server_version(server: ServerConfig) -> str:
    """Return the server's version, as ``"<version> (<codename>)"``."""
    graph = build_tool_graph(build_server_tools(server))
    tool_call = AIMessage(
        content="",
        tool_calls=[{"name": SERVER_VERSION_TOOL, "args": {}, "id": "server-version"}],
    )
    try:
        result = await graph.ainvoke({"messages": [tool_call]})
    except ConsortiumAPIError as exc:
        # The transport's messages name the host and username, never the password.
        raise ServerRequestError(f"Could not get the server version: {exc}") from exc
    return result["messages"][-1].text
