from typing import TypedDict


class StepResult(TypedDict):
    agent: str
    output: str


class SwarmState(TypedDict):
    """State threaded through a swarm run.

    `steps` accumulates one entry per agent that has run so far, in order,
    so each later agent sees the full history. `error` is set (and the run
    short-circuits to END) if any agent's call fails, instead of raising
    out of the graph and losing whatever prior steps already completed.
    `step_count` tracks how many agent turns have run, so a dynamic/looping
    graph can be bounded by `max_steps` instead of running forever.
    `next_node` is bookkeeping set by each node for the shared conditional-
    edge router to read; callers don't need to set it on the initial state.
    """

    task: str
    steps: list[StepResult]
    result: str
    error: str | None
    step_count: int
    next_node: str
