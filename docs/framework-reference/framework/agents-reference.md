# Agents

::: consortium.framework.agents
    options:
        inherited_members:
            - send_to_agent
            - recv_from_agent
            - send_and_recv_from_agent

::: consortium.framework.agents.agent_message_models.RegistrationMessageModel
    options:
        heading_level: 3
        show_root_full_path: false
        inherited_members:
            - from_json
            - to_json

::: consortium.framework.agents.agent_message_models.RegistrationResponseMessageModel
    options:
        heading_level: 3
        show_root_full_path: false
        inherited_members:
            - from_json
            - to_json

::: consortium.framework.agents.base_agent_hook.AgentLifecycleEvent
    options:
        heading_level: 3
        show_root_full_path: false
        inherited_members: false

::: consortium.framework.agents.base_agent_hook.BaseAgentHook
    options:
        heading_level: 3
        show_root_full_path: false
        inherited_members:
            - send_to_agent
            - recv_from_agent
            - send_and_recv_from_agent
