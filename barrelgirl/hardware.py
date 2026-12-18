"""The machine a result was measured on (card 49, step 1 of the hardware toggle).

probe(kind, version)   the hardware block of THIS machine: host, GPUs (name, VRAM), driver, CPU, RAM and the engine kind and
                       version. Every field is best effort: a missing tool (no nvidia-smi on a CPU box) leaves it empty, never
                       raises. Runs where the engine runs: recipe_swap (vLLM and Ollama trials) and stamp on the engine host.
for_base(base, kind)   probe() only when BASE (the engine URL a tool talks to) is on this machine; None for a remote engine,
                       because the local box is then not what was measured. The run folder's manifest or stack.json says it.
resolve(stack, manifest, extras)
                       the hardware block of one run folder: stack.json, then the manifest's live block, then the first result
                       file that carries one. None for runs from before card 49 (step 3 backfills those).
hardware_id(hw)        the key the page toggles on: the host name; api for a hosted model; empty when unknown.
The host name is BENCH_HOST_NAME when set (the site's name for the machine; a Windows box reports its own computer name),
else the system host name.
"""
import ipaddress
import os
import socket
import subprocess
import time
import urllib.parse

SCHEMA = 1


def _run(cmd, runner=None):
    if runner:
        return runner(cmd)
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def gpus(runner=None):
    """[(name, memory MiB)] and the driver version from nvidia-smi; ([], "") without one."""
    out = _run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"], runner)
    found, driver = [], ""
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3 or not parts[0]:
            continue
        try:
            mem = int(float(parts[1]))
        except ValueError:
            mem = None
        found.append({"name": parts[0], "memory_mib": mem})
        driver = driver or parts[2]
    return found, driver


def cpu(cpuinfo=None, lscpu=None):
    """(model, threads). An ARM /proc/cpuinfo has no model name: lscpu then lists one model per core cluster (big.LITTLE),
    joined with a plus sign, for example Cortex-X925 + Cortex-A725 on a GB10."""
    text = _read("/proc/cpuinfo") if cpuinfo is None else cpuinfo
    model = next((l.split(":", 1)[1].strip() for l in text.splitlines() if l.lower().startswith(("model name", "hardware"))), "")
    if not model:
        # a given cpuinfo (tests) never runs lscpu by itself
        out = lscpu if lscpu is not None else ("" if cpuinfo is not None else _run(["lscpu"]))
        names = []
        for l in out.splitlines():
            if l.lower().startswith("model name:"):
                n = l.split(":", 1)[1].strip()
                if n and n not in names:
                    names.append(n)
        model = " + ".join(names)
    threads = sum(1 for l in text.splitlines() if l.startswith("processor")) or os.cpu_count() or None
    return model, threads


def ram_gib(meminfo=None):
    text = _read("/proc/meminfo") if meminfo is None else meminfo
    for l in text.splitlines():
        if l.startswith("MemTotal:"):
            try:
                return round(int(l.split()[1]) / 1048576, 1)
            except (IndexError, ValueError):
                return None
    return None


def probe(kind="vllm", version=None, host=None, runner=None, cpuinfo=None, meminfo=None, lscpu=None):
    g, driver = gpus(runner)
    model, threads = cpu(cpuinfo, lscpu)
    vram = sum(x["memory_mib"] or 0 for x in g)
    return {"schema": SCHEMA, "host": host or os.environ.get("BENCH_HOST_NAME") or socket.gethostname().split(".")[0], "gpus": g, "gpu_count": len(g),
            "vram_gib": round(vram / 1024, 1) if vram else None,
            # a GPU without its own memory total shares system memory (GB10): the RAM figure is then the model's memory too
            "unified_memory": bool(g) and all(x["memory_mib"] is None for x in g),
            "driver": driver or None, "cpu": model or None,
            "cpu_threads": threads, "ram_gib": ram_gib(meminfo), "engine": {"kind": kind, "version": version or None},
            "probed": time.strftime("%Y-%m-%dT%H:%M:%S%z")}


def api(provider=None):
    """A hosted model through the gateway: no machine of ours was measured."""
    return {"schema": SCHEMA, "host": None, "gpus": [], "gpu_count": 0, "engine": {"kind": "api", "version": None},
            "provider": provider or None, "probed": time.strftime("%Y-%m-%dT%H:%M:%S%z")}


def _local_addresses():
    addrs = {"localhost"}
    try:
        name = socket.gethostname()
        addrs.add(name); addrs.add(name.split(".")[0])
        for info in socket.getaddrinfo(name, None):
            addrs.add(info[4][0])
    except OSError:
        pass
    out = _run(["hostname", "-I"])
    addrs.update(out.split())
    return addrs


def is_local(base, local=None):
    host = (urllib.parse.urlparse(base).hostname or "").lower()
    if not host:
        return False
    try:
        if ipaddress.ip_address(host).is_loopback:
            return True
    except ValueError:
        pass
    return host in (local if local is not None else _local_addresses())


def for_base(base, kind="vllm", version=None, local=None, **kw):
    if kind == "api":
        return api()
    return probe(kind, version, **kw) if is_local(base, local) else None


def resolve(stack=None, manifest=None, extras=()):
    for hw in ((stack or {}).get("hardware"), ((manifest or {}).get("live") or {}).get("hardware")):
        if isinstance(hw, dict):
            return hw
    for d in extras:
        if isinstance(d, dict) and isinstance(d.get("hardware"), dict):
            return d["hardware"]
    return None


def hardware_id(hw):
    if not isinstance(hw, dict):
        return ""
    if (hw.get("engine") or {}).get("kind") == "api":
        return "api"
    return hw.get("host") or ""
