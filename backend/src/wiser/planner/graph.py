"""LangGraph, inside one step, with no checkpointer.

ADR 0007 decision 3 is precise about the arrangement and about its limits.
The Postgres step machine owns durability, recovery and the approval wait. A
graph is built here from the planner record at the start of a step and thrown
away at the end of it, so no framework state outlives a step and there is
exactly one commit authority. The checkpointer was rejected because it runs on
psycopg, which contradicts ADR 0002's asyncpg discipline, and because it would
commit on its own schedule inside a transaction the worker already owns.

The ADR is equally plain that LangGraph does very little here: a planner step
is prepare, call, shape, and the research fan-out is a loop over topics that
the step machine already spreads across runs. The dependency is adopted now
because Phase 3's session and quiz flow genuinely branches, and arriving there
against code that never anticipated it is the cost this avoids.

What it does buy today is real, if small: the three phases of a step are named
nodes with explicit edges, so a step that fails says which phase failed, and
Phase 3 can add a branch without restructuring a function.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph


class StepState(TypedDict, total=False):
    """What flows through one step's graph.

    Deliberately small and plain. Anything that needs to survive the step is
    in the planner record in Postgres, not here, which is the whole point of
    decision 3.
    """

    context: dict[str, Any]
    prompt: str
    system: str
    response: Any
    result: Any
    phase: str


Node = Callable[[StepState], Awaitable[StepState]]


def build_step_graph(*, prepare: Node, call: Node, shape: Node):
    """prepare, call, shape, compiled fresh for one step and discarded."""
    graph = StateGraph(StepState)
    graph.add_node("prepare", prepare)
    graph.add_node("call", call)
    graph.add_node("shape", shape)
    graph.add_edge(START, "prepare")
    graph.add_edge("prepare", "call")
    graph.add_edge("call", "shape")
    graph.add_edge("shape", END)
    return graph.compile()


async def run_step_graph(
    *,
    context: dict[str, Any],
    prepare: Node,
    call: Node,
    shape: Node,
) -> Any:
    """Run one step's graph and return what ``shape`` produced."""
    compiled = build_step_graph(prepare=prepare, call=call, shape=shape)
    final: StepState = await compiled.ainvoke({"context": context, "phase": "start"})
    return final.get("result")
