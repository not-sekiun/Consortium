from consortium.framework.agents import BaseAgentHandler


class AgentHandler(BaseAgentHandler):
    label = "consortium.handlers.mock_2"
    name = "Mock Agent Handler 2"
    description = "Handles the tasks of mock agent 2 in the API tests."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"test"}
    agent_type = "mock_beta"
