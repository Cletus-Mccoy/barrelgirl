#!/usr/bin/env python3
"""The bench standard (barrelgirl card 29): one suite, every model, nothing optional.

Owner rule (2026-12-08): benching holds every model to the same standard. Every model runs the whole suite below on the standard
stack; a part it has not run shows as thin evidence on the page (the evidence ring), never as an optional extra that some models
have and others do not. Results on another tool profile hash or a non-comparable stack are never compared with standard results.

This module is the one definition. The evidence ring (bench_atlas.evidence_record), the agent task runner and the tests read it;
the protocol (docs/BENCH-PROTOCOL.md, "The bench standard") states it in words. Changing the standard is a change here, reviewed
like code, and it changes what full evidence means for every model at once.

usage: standard.py   print the standard as JSON"""
import json

VERSION = 4   # 2: agent tasks step 2 (longsession, verify, ambiguity), card 25; 3: the utility tests, card 40; 4: agent load speed, card 41

STANDARD = {
    # speed: the speed suite by prompt size, single and 8 concurrent requests (vbench2.py)
    "speed": {"suite": "vbench2"},
    # production-shaped speed: concurrent multi-turn agent sessions with a reused prefix, contexts around 64k (agent_load.py, a vbench2 row)
    "agent_load": {"profile": "agents4-64k"},
    # context ladder v1: one correct tool call after a schema lookup at every rung, up to the model's served context
    "ladder": {"rungs": [8000, 20000, 40000, 60000, 80000, 100000, 130000], "reps": 5},
    # context ladder v2: multi-step sessions with injected errors; a session is built to grow to about 40k
    "ladder2": {"sessions": 5, "depth": 40000},
    # real agents over A2A through the gateway
    "a2a": {"agents": ["agent-zero", "hermes", "openclaw"], "episodes": ["control_ok", "empty_search", "blocked"], "reps": 5},
    # agent tasks on the standard tool profiles: all three are required, so tool load and tool delivery are measured for everyone
    "tasks": {"profiles": ["small", "realistic", "eager"], "tasks": ["multistep", "discovery", "recovery", "stop", "longsession", "verify", "ambiguity"],
              "reps": 3},
    # utility tests: the jobs other software hands a small model, with the consumers' real prompts on the public fixture (utility.py)
    "utility": {"tasks": ["graphify", "compress", "memorize", "dream"], "reps": 3},
}

# How much each part of the standard is worth as evidence behind a score: harder evidence weighs more.
WEIGHTS = {
    "a2a_cell": 1,
    "ladder_rung": {8000: 1, 20000: 1, 40000: 2, 60000: 2, 80000: 3, 100000: 3, 130000: 4},
    "ladder2": 12,
    "task": {"multistep": 2, "discovery": 2, "recovery": 3, "stop": 3, "longsession": 3, "verify": 2, "ambiguity": 2},
    "utility": {"graphify": 3, "compress": 2, "memorize": 2, "dream": 3},
    "agent_load": 4,
}


def a2a_cells():
    s = STANDARD["a2a"]
    return len(s["agents"]) * len(s["episodes"])


def max_weights():
    """Full evidence per family, as the evidence ring counts it."""
    return {"agents": float(a2a_cells() * WEIGHTS["a2a_cell"]), "context ladder": float(sum(WEIGHTS["ladder_rung"].values())),
            "ladder v2": float(WEIGHTS["ladder2"]),
            "agent tasks": float(sum(WEIGHTS["task"][t] for t in STANDARD["tasks"]["tasks"]) * len(STANDARD["tasks"]["profiles"])),
            "utility": float(sum(WEIGHTS["utility"][t] for t in STANDARD["utility"]["tasks"])), "agent load": float(WEIGHTS["agent_load"])}


if __name__ == "__main__":
    print(json.dumps({"version": VERSION, "standard": STANDARD, "weights": {k: v if not isinstance(v, dict) else {str(a): b for a, b in v.items()}
                                                                          for k, v in WEIGHTS.items()}, "max": max_weights()}, indent=1))
