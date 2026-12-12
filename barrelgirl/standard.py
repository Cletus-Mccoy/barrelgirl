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

# The tier of each agent task (agent_tasks.TASKS carries the same tiers; kept here so lanes can pick tiers without importing it).
TASK_TIERS = {"multistep": "medium", "discovery": "medium", "recovery": "hard", "stop": "hard", "longsession": "hard",
              "verify": "medium", "ambiguity": "medium"}


# Lanes (owner 2026-12-12, card 42): the Verdict judges two kinds of model apart. The suite above stays the same for every model;
# a lane only says which parts JUDGE a model, how deep its context ladder has to go and which score is its headline.
#   chat     the larger models, judged as before: agent readiness (agent score x weakest context rung, ladder to 130k), every part of
#            the standard counts as evidence.
#   utility  small models only (the jobs other software hands a small model), judged with a lower max context: utility readiness
#            (weighted utility score x weakest ladder v1 rung up to max_context); A2A agent cells and the agent load row are not
#            required (an Ollama-only model cannot route agents).
# A model is in the utility lane when its total parameters are at or below max_params_b; when the parameter count is unknown, when
# its weights are at or below max_weights_gb; with neither known it stays in the chat lane. Parameters come from the weights.json
# entry ("params", billions), else the model name (27B, qwen3:8b), else bench_atlas.KNOWN_PARAMS. A weights.json entry may carry
# "lane": "chat" or "utility" to override the rule for one model (weights.py keeps hand-added keys unless --refresh).
LANES = {
    "chat": {"label": "Chat", "max_context": 130000,
             "parts": ["agents", "context ladder", "ladder v2", "agent tasks", "agent load", "utility"]},
    "utility": {"label": "Utility", "max_params_b": 16.0, "max_weights_gb": 17.0, "max_context": 65536,
                "parts": ["speed", "context ladder", "ladder v2", "utility", "agent tasks"],
                # owner 2026-12-12: utility completion may include tier 1 agentic work (the medium agent tasks), but the utility
                # functions weigh more. Only these agent tasks judge a utility model, and its utility tests count utility_scale times
                # their WEIGHTS, so they are the largest part of its evidence.
                "task_tiers": ["medium"], "utility_scale": 5},
}
DEFAULT_LANE = "chat"
# evidence weight of the speed suite, a part only lanes that list "speed" count (the chat lane's speed sits on the x axis and in agent load)
SPEED_WEIGHT = 4


def lane_of(params_b=None, weights_gb=None, override=None):
    """(lane, why). params_b: total parameters in billions or None; weights_gb: weight files in GB or None; override: a lane name or None."""
    u = LANES["utility"]
    if override in LANES:
        return override, "set to %s in weights.json" % override
    if params_b is not None:
        if params_b <= u["max_params_b"]:
            return "utility", "%gB parameters, at or below %gB" % (params_b, u["max_params_b"])
        return "chat", "%gB parameters, above %gB" % (params_b, u["max_params_b"])
    if weights_gb is not None:
        if weights_gb <= u["max_weights_gb"]:
            return "utility", "parameters unknown, %g GB weights at or below %g GB" % (weights_gb, u["max_weights_gb"])
        return "chat", "parameters unknown, %g GB weights above %g GB" % (weights_gb, u["max_weights_gb"])
    return DEFAULT_LANE, "size unknown"


def lane_tasks(lane):
    """The agent tasks that judge a lane: every standard task, or only those whose tier is in the lane's task_tiers."""
    tiers = LANES[lane].get("task_tiers")
    return [t for t in STANDARD["tasks"]["tasks"] if not tiers or TASK_TIERS.get(t) in tiers]


def utility_scale(lane):
    """How many times its WEIGHTS the utility part counts in a lane's evidence (1 unless the lane says otherwise)."""
    return LANES[lane].get("utility_scale", 1)


def lane_rungs(lane):
    """The ladder v1 rungs that judge a lane: the standard rungs at or below its max context."""
    return [r for r in STANDARD["ladder"]["rungs"] if r <= LANES[lane]["max_context"]]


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
    print(json.dumps({"version": VERSION, "standard": STANDARD, "lanes": LANES, "weights": {k: v if not isinstance(v, dict) else {str(a): b for a, b in v.items()}
                                                                          for k, v in WEIGHTS.items()}, "max": max_weights()}, indent=1))
