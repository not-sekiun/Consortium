from consortium.framework.agents import BaseAgentHandler

from .mock_capability import (
    MockBlockingCapability,
    MockCapability,
    MockStreamingCapability,
)


class AgentHandler(BaseAgentHandler):
    label = "consortium.handlers.mock_1"
    name = "Mock Agent Handler 1"
    description = "Handles the tasks of mock agent 1 in the API tests."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"test"}
    agent_type = "mock_alpha"
    capabilities = {MockCapability, MockBlockingCapability, MockStreamingCapability}
