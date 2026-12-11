"""Permission checks on the tool calls the harness agent makes.

`policy` decides, without LangChain: a tool says how risky one call is, and the
operator's mode says how much they want to be asked. `tagging` lets a tool carry its
risk rules in code, `middleware` enforces the decisions in the agent graph, and
`review` is what a person sees and answers when a call needs approval.
"""
