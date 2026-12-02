"""A toolbox of RE and forensics capabilities: skills, tool detection, MCP.

Two halves that meet at one idea. A *skill* is a written procedure plus the
tools it needs; an *MCP server* is a live process that lends the agent those
tools. Neither is useful on its own: a checklist that names `ghidra` while
Ghidra is not installed is a lie the agent will act on, and a server whose
client cannot see it is dead weight. So readiness is computed here, once, from
what is actually on the machine.
"""
