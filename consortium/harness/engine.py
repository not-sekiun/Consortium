from pathlib import Path

from langchain.agents import create_agent

from consortium.harness.exceptions import AgentRunError
from consortium.harness.load_model import load_model


class Engine:
    """Load a model from YAML and create an agent ready to receive prompts."""

    def __init__(self, config_path: str | Path) -> None:
        self.model = load_model(config_path=config_path)
        self.agent = create_agent(
            model=self.model,
            tools=[],
        )

    def run(self, prompt: str = "Say hello world.") -> str:
        """Send a prompt to the agent and return its final text response."""
        try:
            result = self.agent.invoke(
                {"messages": [{"role": "user", "content": prompt}]}
            )
            return result["messages"][-1].text
        except Exception as exc:
            # Provider exceptions can contain API keys or other config values.
            raise AgentRunError(
                "Agent run failed. Check the model name, credentials, and backend "
                "connection. For Ollama, ensure the server is running and the "
                "model is installed."
            ) from exc
