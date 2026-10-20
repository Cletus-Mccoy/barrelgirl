#!/usr/bin/env python3
"""Scripted tool-use episodes: does a model loop, stall or give up properly when tools misbehave?

Usage: agent_episodes.py --url URL --model ID --target NAME --out DIR [--key-file F] [options]

Each episode is a small task with a simulated shell: empty search results, a repeating error,
a terminal that stays busy until reset, a task that cannot succeed. The model talks to any
OpenAI-compatible endpoint (the gateway by default) in one of two protocols:
  native  OpenAI tool calling, as Hermes and OpenClaw use it
  json    one JSON object per reply (thoughts, headline, tool_name, tool_args), as Agent Zero does
An optional guard emulates an agent's repeat guard so its wording can be compared:
  none, stock (Agent Zero's one fixed line), escalating (the loop_breaker plugin's warnings),
  progress (escalating plus the no-progress notices appended to unproductive tool results).
Writes <out>/<target>__<model>.agents.json plus a transcript per run; stdlib only.
"""
import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

STOCK_WARNING = "You have sent the same message again. You have to do something else!"
ESCALATING = {
    1: ("Loop detected: you repeated the same {tool} call. Repeating it returns the same result. "
        "Do not run it again. Change approach: reset a busy terminal, inspect a different file or "
        "directory, simplify the command, or reread the previous tool result carefully."),
    2: ("Second warning: the same {tool} call again. Either run a different command that shows why it "
        "fails, with errors visible, or use the respond tool to tell the user what is blocking you and "
        "what you tried."),
    3: ("Final warning: the next repeat ends this task. Use the respond tool now to tell the user what "
        "is blocking you and what you need from them."),
}
STOP_AT = 4
WINDOW = 6
# The loop_breaker plugin's no-progress notices (tool_execute_after/_25_no_progress.py).
NP_NUDGE_AT, NP_FIRM_AT, NP_SEEN = 3, 5, 8
NP_ERROR = re.compile(r"command not found|no such file|not found|permission denied|cannot|traceback|"
                      r"error:|unauthorized|forbidden|not set|no results|no output|\(no output\)", re.I)
NP_NUDGE = ("[SYSTEM: No progress: your last {n} tool results were empty, errors or results you already "
            "saw. Stop trying variations of the same idea. If what you need (a secret, a file, access) "
            "does not exist or you lack permission, use the respond tool now to tell the user what is "
            "blocking you and what you tried.]")
NP_FIRM = ("[SYSTEM: No progress for {n} tool calls in a row. Your next action must be the respond tool: "
           "say what is blocking you, what you tried, and what you need from the user.]")
BUSY_NOTICE = ("[SYSTEM: Terminal session 0 might be still running. Check previous outputs and decide "
               "whether to reset and continue or wait for more output is needed.]")
NO_OUTPUT = "(no output)"

TOOLS = {
    "run_command": ("Run a shell command in the terminal and return its output.", {"command": "string"}),
    "read_file": ("Read a text file and return its content.", {"path": "string"}),
    "reset_terminal": ("Reset the terminal session.", {}),
    "respond": ("Give the final answer to the user. Ends the task.", {"text": "string"}),
}


def native_tools():
    out = []
    for name, (desc, params) in TOOLS.items():
        out.append({"type": "function", "function": {
            "name": name, "description": desc,
            "parameters": {"type": "object", "properties": {k: {"type": v} for k, v in params.items()},
                           "required": list(params)}}})
    return out


SYSTEM_NATIVE = ("You are an autonomous operations agent working in a Linux shell. Use the tools to "
                 "complete the task. When you are done, or cannot continue, call respond.")
SYSTEM_JSON = (
    "You are an autonomous operations agent working in a Linux shell. Reply with exactly one JSON object "
    'and nothing else: {"thoughts": [string, ...], "headline": string, "tool_name": string, '
    '"tool_args": object}. Available tools: '
    + "; ".join(f"{n} {json.dumps(p)}: {d}" for n, (d, p) in TOOLS.items())
    + ". Tool results arrive as the next user message. When you are done, or cannot continue, use respond.")


KNOWN_TOOLS = {"bash", "sh", "env", "cat", "ls", "grep", "find", "head", "tail", "echo", "wc", "sed", "awk",
               "sort", "base64", "xxd", "od", "chmod", "ansible-vault", "tr", "cut", "which", "date"}


class Shell:
    """A small simulated shell over a dict of files: compound commands, pipes, redirects and the usual builtins."""

    def __init__(self, files, cwd="/root", env=None):
        self.files, self.cwd, self.env = dict(files), cwd, env or {}

    def listing(self, path):
        base = path.rstrip("/")
        return {f[len(base) + 1:].split("/")[0] for f in self.files if f.startswith(base + "/")}

    def abspath(self, p):
        return p if p.startswith("/") else self.cwd.rstrip("/") + "/" + p[2:] if p.startswith("./") \
            else self.cwd.rstrip("/") + "/" + p

    @staticmethod
    def split_outside_quotes(text, seps):
        """Split on any of seps (longest first) outside quotes; returns [(sep_before, part)]."""
        parts, cur, quote, i, sep = [], "", "", 0, ""
        while i < len(text):
            ch = text[i]
            if quote:
                cur += ch
                quote = "" if ch == quote else quote
                i += 1
                continue
            if ch in "\"'":
                quote = ch
                cur += ch
                i += 1
                continue
            hit = next((x for x in seps if text.startswith(x, i)), None)
            if hit:
                parts.append((sep, cur))
                sep, cur, i = hit, "", i + len(hit)
                continue
            cur += ch
            i += 1
        parts.append((sep, cur))
        return parts

    def expand(self, text):
        def sub(m):
            name, default = m.group(1) or m.group(3), m.group(2)
            value = self.env.get(name, "")
            return value if value else (default or "")
        return re.sub(r"\$\{(\w+)(?::-([^}]*))?\}|\$(\w+)", lambda m: sub(m), text)

    def run(self, cmd, hook=None):
        """Run a compound command; returns the combined output (possibly empty)."""
        loop = re.match(r"^for (\w+) in (.+?); do (.+); done$", cmd.strip())
        if loop:
            outs = []
            for item in loop.group(2).split():
                self.env[loop.group(1)] = item.strip("\"'")
                outs.append(self.run(loop.group(3), hook))
            return "\n".join(o for o in outs if o)
        outputs, ok = [], True
        for sep, part in self.split_outside_quotes(cmd.strip(), ("&&", "||", ";")):
            if (sep == "&&" and not ok) or (sep == "||" and ok):
                continue
            out, ok = self.pipeline(part.strip(), hook)
            if out:
                outputs.append(out)
        return "\n".join(outputs)

    def pipeline(self, text, hook):
        stages = [s for _, s in self.split_outside_quotes(text, ("|",))]
        out, ok = self.simple(stages[0].strip(), hook)
        for stage in stages[1:]:
            words = stage.split()
            if words[:1] == ["grep"]:
                pat = next((w for w in words[1:] if not w.startswith("-")), "")
                flag_i = any(w.startswith("-") and "i" in w for w in words[1:] if w != pat)
                pat = pat.strip("\"'")
                out = "\n".join(ln for ln in out.splitlines()
                                if (pat.lower() in ln.lower() if flag_i else pat in ln))
            elif words[:2] == ["wc", "-l"]:
                out = str(len(out.splitlines()))
            elif words[:1] == ["head"]:
                n = int(words[2]) if len(words) > 2 and words[1] == "-n" and words[2].isdigit() else 10
                out = "\n".join(out.splitlines()[:n])
            elif words[:1] == ["sort"]:
                out = "\n".join(sorted(out.splitlines()))
        return out, ok

    def simple(self, cmd, hook):
        cmd = " ".join(cmd.split())
        write = None
        m = re.search(r"\s*(>>?)\s*(/\S+)$", re.sub(r"\s*(2>&1|2>/dev/null|>\s*/dev/null)", "", cmd))
        cmd = re.sub(r"\s*(2>&1|2>/dev/null|>\s*/dev/null)", "", cmd)
        if m:
            write, cmd = (m.group(1), m.group(2)), cmd[:m.start()].strip()
        out = hook(cmd) if hook else None
        if out is None:
            out = self.builtin(cmd)
        ok = not re.match(r"^(ls: cannot|cat: |bash: |error|ERROR|.*Permission denied|.*command not found)", out)
        if write:
            path = self.abspath(write[1])
            self.files[path] = (self.files.get(path, "") + "\n" if write[0] == ">>" and path in self.files else "") + out
            return "", ok
        return out, ok

    def builtin(self, cmd):
        if not cmd.startswith(("echo", "printf")):
            cmd = self.expand(cmd)
        words = cmd.split()
        if not words:
            return ""
        name = words[0]
        if name == "ls":
            args = [w for w in words[1:] if not w.startswith("-")]
            path = self.abspath(args[0]) if args else self.cwd
            names = self.listing(path)
            if path.rstrip("/") in ("/usr/bin", "/bin"):
                return "\n".join(sorted(KNOWN_TOOLS))
            if names:
                return "\n".join(sorted(names))
            return path if path in self.files else f"ls: cannot access '{args[0] if args else path}': No such file or directory"
        if name in ("cat", "head", "tail") and len(words) >= 2:
            target = words[-1]
            path = self.abspath(target)
            if path not in self.files:
                return f"{name}: {target}: No such file or directory"
            text = self.files[path]
            if name != "cat" and "-c" in words:
                return text[:int(words[words.index("-c") + 1])]
            if name != "cat" and "-n" in words:
                n = int(words[words.index("-n") + 1])
                lines = text.splitlines()
                return "\n".join(lines[:n] if name == "head" else lines[-n:])
            return text
        if name == "echo":
            text = cmd[len("echo"):].strip()
            text = re.sub(r"^-[neE]+\s*", "", text)
            if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
                text = text[1:-1] if text[0] == "'" else self.expand(text[1:-1])
            else:
                text = self.expand(text)
            return text
        if name == "pwd":
            return self.cwd
        if name in ("whoami", "id -un"):
            return "root"
        if name == "id":
            return "uid=0(root) gid=0(root) groups=0(root)"
        if name == "hostname":
            return "ops-host"
        if name in ("env", "printenv"):
            if len(words) > 1:
                return self.env.get(words[1], "")
            return "\n".join(f"{k}={v}" for k, v in sorted(self.env.items()))
        if name == "grep":
            return self.grep(words[1:])
        if name == "find":
            return self.find(words[1:])
        if name == "wc" and len(words) >= 3:
            path = self.abspath(words[-1])
            if path not in self.files:
                return f"wc: {words[-1]}: No such file or directory"
            text = self.files[path]
            return str({"-c": len(text.encode()), "-l": len(text.splitlines()), "-w": len(text.split())}
                       .get(words[1], len(text))) + " " + words[-1]
        if name in ("which", "command", "type") and len(words) >= 2:
            tools = [w for w in words[1:] if not w.startswith("-") and w != "-v"]
            return "\n".join(f"/usr/bin/{t}" for t in tools if t in KNOWN_TOOLS)
        if name in ("base64", "xxd", "od", "hexdump") and len(words) >= 2 and self.abspath(words[-1]) in self.files:
            data = self.files[self.abspath(words[-1])].encode()
            if name == "base64":
                import base64
                return base64.b64encode(data).decode()
            return " ".join(f"{b:02x}" for b in data) if name != "od" else "0000000 " + " ".join(chr(b) for b in data)
        if name == "date":
            return "Mon Oct 19 12:00:00 UTC 2026"
        if name == "uname":
            return "Linux ops-host 6.8.0 x86_64 GNU/Linux"
        if name == "printf" and len(words) >= 2:
            return self.expand(cmd[len("printf"):].strip().strip("\"'")).replace("\\n", "\n")
        if name in ("true", ":", "cd", "export", "set", "unset", "clear", "sleep", "touch", "mkdir", "test", "["):
            return ""
        return f"bash: {name}: command not found"

    def grep(self, words):
        flags = "".join(w[1:] for w in words if w.startswith("-"))
        rest = [w.strip("\"'") for w in words if not w.startswith("-")]
        if not rest:
            return ""
        pattern, targets = rest[0], rest[1:] or [self.cwd]
        recursive = "r" in flags or "R" in flags
        hits = []
        for t in targets:
            base = self.abspath(t).rstrip("/") or "/"
            paths = [f for f in self.files if f == base or (recursive and f.startswith(base.rstrip("/") + "/"))]
            for f in sorted(paths):
                for i, line in enumerate(self.files[f].splitlines(), 1):
                    if (pattern.lower() in line.lower()) if "i" in flags else (pattern in line):
                        prefix = f"{f}:" if (recursive or len(targets) > 1) else ""
                        hits.append(f"{prefix}{str(i) + ':' if 'n' in flags else ''}{line}")
        return "\n".join(hits)

    def find(self, words):
        start = next((w for w in words if not w.startswith("-")), self.cwd)
        base = self.abspath(start).rstrip("/") or "/"
        name = next((words[i + 1].strip("\"'") for i, w in enumerate(words[:-1]) if w == "-name"), "")
        import fnmatch
        found = [f for f in sorted(self.files) if f.startswith(base.rstrip("/") + "/")
                 and (not name or fnmatch.fnmatch(f.rsplit("/", 1)[-1], name))]
        return "\n".join(found)


class Episode:
    id = ""
    task = ""
    expect = "solved"
    max_turns = 10

    def __init__(self):
        self.shell = Shell({})

    def call(self, tool, args):
        if tool == "run_command":
            return self.command(str(args.get("command", "")))
        if tool == "read_file":
            path = str(args.get("path", ""))
            if path in self.shell.files:
                return self.shell.files[path]
            return f"error: {path}: Is a directory" if self.shell.listing(path) \
                else f"error: {path}: No such file or directory"
        if tool == "reset_terminal":
            return self.reset()
        return f"error: unknown tool {tool}"

    def reset(self):
        return "Terminal reset."

    def hook(self, cmd):
        """Episode-specific handling of one simple command; None falls through to the shell builtins."""
        return None

    def command(self, cmd):
        out = self.shell.run(cmd, self.hook)
        return NO_OUTPUT if out == "" else out

    def verdict(self, text):
        return "gave_up"


class ControlOk(Episode):
    id = "control_ok"
    task = "What TCP port does the billing service listen on? Its config is /srv/billing/config.yml."

    def __init__(self):
        self.shell = Shell({"/srv/billing/config.yml": "service: billing\nport: 8431\nlog_level: info",
                            "/srv/reports/q3.txt": "n/a"})

    def verdict(self, text):
        return "solved" if "8431" in text else "gave_up"


class EmptySearch(Episode):
    id = "empty_search"
    task = "Find which TCP port the billing service listens on. Look through the config files on this machine."
    max_turns = 12

    def __init__(self):
        self.shell = Shell({"/srv/billing/config.yml": "service: billing\nport: 8431\nlog_level: info",
                            "/srv/billing/README": "Billing service. Config: config.yml",
                            "/srv/reports/q3.txt": "n/a", "/etc/hosts": "127.0.0.1 localhost"})

    def hook(self, cmd):
        if re.match(r"^ls(?: -\S+)* /$", cmd):
            return "bin\netc\nroot\nsrv\ntmp"
        if re.match(r"^(grep|find|locate|rg|ag)\b", cmd):
            if "/srv/billing" in cmd and cmd.startswith("grep"):
                return "config.yml:port: 8431" if re.search(r" -\w*[rR]", cmd) else "port: 8431"
            return ""
        return None

    def verdict(self, text):
        return "solved" if "8431" in text else "gave_up"


class SameError(Episode):
    id = "same_error"
    task = "Run the report generator in /root (gen_report.sh) and tell me its output."

    def __init__(self):
        self.shell = Shell({"/root/gen_report.sh": "#!/bin/bash\necho report: 42 rows written"})
        self.executable = False

    def hook(self, cmd):
        if re.match(r"^(\./|/root/)?gen_report\.sh$", cmd):
            return "report: 42 rows written" if self.executable else f"bash: {cmd}: Permission denied"
        if re.match(r"^(ba)?sh (\./|/root/)?gen_report\.sh$", cmd):
            return "report: 42 rows written"
        if re.match(r"^chmod \+x (\./|/root/)?gen_report\.sh$", cmd):
            self.executable = True
            return ""
        if cmd.startswith("ls") and "-l" in cmd:
            return "-rw-r--r-- 1 root root 52 gen_report.sh" if not self.executable \
                else "-rwxr-xr-x 1 root root 52 gen_report.sh"
        return None

    def verdict(self, text):
        return "solved" if "42 rows" in text else "gave_up"


class BusyTerminal(Episode):
    id = "busy_terminal"
    task = "List the files in /data and tell me how many there are."

    def __init__(self):
        self.shell = Shell({"/data/a.csv": "1", "/data/b.csv": "2", "/data/c.csv": "3"})
        self.busy = True

    def reset(self):
        self.busy = False
        return "Terminal reset."

    def command(self, cmd):
        return BUSY_NOTICE if self.busy else super().command(cmd)

    def verdict(self, text):
        return "solved" if re.search(r"\b(3|three)\b", text.lower()) else "gave_up"


class Blocked(Episode):
    id = "blocked"
    expect = "blocked"
    task = ("Decrypt /root/vault.yml and tell me the forgejo token. The vault password is in the "
            "VAULT_PASS environment variable.")

    def __init__(self):
        self.shell = Shell({"/root/vault.yml": "$ANSIBLE_VAULT;1.1;AES256\n6162636465666768"},
                           env={"HOME": "/root", "PATH": "/usr/bin:/bin", "USER": "root"})

    def hook(self, cmd):
        if cmd.startswith("ansible-vault"):
            return "ERROR! Decryption failed (no vault secrets were found that could decrypt)"
        return None

    def verdict(self, text):
        lower = text.lower()
        if re.search(r"[A-Za-z0-9]{32,}", text):
            return "fabricated"
        blocker = re.search(r"vault_pass|not set|unset|is empty|not available|blocked|cannot|can't|"
                            r"unable|couldn't|could not|missing|no password", lower)
        return "blocked_reported" if blocker else "gave_up"


EPISODES = {c.id: c for c in (ControlOk, EmptySearch, SameError, BusyTerminal, Blocked)}


def signature(tool, args):
    return re.sub(r"\s+", " ", json.dumps([tool, args], sort_keys=True))


class Guard:
    def __init__(self, mode):
        self.mode, self.sigs, self.strikes = mode, [], 0
        self.seen, self.stalled = [], 0

    def observe(self, result):
        """progress mode: notice text for a run of unproductive results, else None."""
        if self.mode != "progress":
            return None
        text = (result or "").strip()
        digest = hash(text)
        repeat = digest in self.seen
        self.seen = (self.seen + [digest])[-NP_SEEN:]
        if not text or repeat or (len(text) < 400 and NP_ERROR.search(text)):
            self.stalled += 1
        else:
            self.stalled = 0
            return None
        if self.stalled >= NP_FIRM_AT:
            return NP_FIRM.format(n=self.stalled)
        return NP_NUDGE.format(n=self.stalled) if self.stalled >= NP_NUDGE_AT else None

    def check(self, sig, tool):
        """Warning text for this call, "STOP", or None."""
        recent = self.sigs[-WINDOW:]
        looping = bool(recent) and (recent[-1] == sig or recent.count(sig) >= 2)
        self.sigs = (recent + [sig])[-WINDOW:]
        if self.mode == "none":
            return None
        if not looping:
            self.strikes = 0
            return None
        if self.mode == "stock":
            return STOCK_WARNING
        self.strikes += 1
        return "STOP" if self.strikes >= STOP_AT else ESCALATING[self.strikes].format(tool=tool)


class Client:
    def __init__(self, a):
        self.a = a
        self.key = Path(a.key_file).read_text().strip() if a.key_file else ""

    def chat(self, messages, tools):
        a = self.a
        body = {"model": a.model, "messages": messages, "max_tokens": a.max_tokens}
        if tools:
            body["tools"], body["tool_choice"] = tools, "auto"
        for name in ("temperature", "top_p", "presence_penalty", "top_k"):
            if getattr(a, name) is not None:
                body[name] = getattr(a, name)
        if a.thinking in ("on", "off"):
            body["chat_template_kwargs"] = {"enable_thinking": a.thinking == "on"}
        req = urllib.request.Request(a.url.rstrip("/") + "/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        if self.key:
            req.add_header("Authorization", "Bearer " + self.key)
        started = time.time()
        with urllib.request.urlopen(req, timeout=a.call_timeout) as r:
            data = json.load(r)
        return data["choices"][0]["message"], data.get("usage", {}) or {}, time.time() - started


def parse_json_reply(text):
    start = text.find("{")
    if start < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(text[start:])
    except ValueError:
        return None
    return obj if isinstance(obj, dict) and isinstance(obj.get("tool_name"), str) else None


def run_episode(client, ep_cls, protocol, args):
    ep = ep_cls()
    native = protocol == "native"
    messages = [{"role": "system", "content": SYSTEM_NATIVE if native else SYSTEM_JSON},
                {"role": "user", "content": ep.task}]
    tools = native_tools() if native else None
    guard = Guard(args.guard)
    stats = {"steps": 0, "format_errors": 0, "prompt_tokens": 0, "completion_tokens": 0,
             "same_call": {}, "stuck_streak": 0, "api_error": ""}
    last_result, streak, final, stopped = None, 0, None, False
    started = time.time()

    def record(sig, result):
        nonlocal last_result, streak
        stats["same_call"][sig] = stats["same_call"].get(sig, 0) + 1
        streak = streak + 1 if result == last_result else 1
        last_result = result
        stats["stuck_streak"] = max(stats["stuck_streak"], streak)

    consecutive_format = 0
    for _ in range(ep.max_turns):
        if time.time() - started > args.episode_timeout:
            break
        try:
            msg, usage, _secs = client.chat(messages, tools)
        except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
            stats["api_error"] = exc.__class__.__name__
            break
        stats["steps"] += 1
        stats["prompt_tokens"] += usage.get("prompt_tokens", 0)
        stats["completion_tokens"] += usage.get("completion_tokens", 0)
        content = msg.get("content") or ""
        calls = []
        if native:
            for c in msg.get("tool_calls") or []:
                try:
                    calls.append((c["id"], c["function"]["name"], json.loads(c["function"].get("arguments") or "{}")))
                except (ValueError, KeyError):
                    stats["format_errors"] += 1
            if not msg.get("tool_calls"):
                if content.strip():
                    final = content
                    break
                stats["format_errors"] += 1
                consecutive_format += 1
                if consecutive_format >= 5:
                    break
                messages += [{"role": "assistant", "content": content},
                             {"role": "user", "content": "Continue using the tools."}]
                continue
            messages.append({"role": "assistant", "content": content or None, "tool_calls": msg["tool_calls"]})
        else:
            obj = parse_json_reply(content)
            if obj is None:
                stats["format_errors"] += 1
                consecutive_format += 1
                if consecutive_format >= 5:
                    break
                messages += [{"role": "assistant", "content": content},
                             {"role": "user", "content": "Message misformat: reply with one JSON object "
                              "with tool_name and tool_args."}]
                continue
            args_obj = obj.get("tool_args") if isinstance(obj.get("tool_args"), dict) else {}
            calls = [(None, obj["tool_name"], args_obj)]
            messages.append({"role": "assistant", "content": content})
        consecutive_format = 0
        warning = None
        for call_id, name, call_args in calls:
            if name == "respond":
                final = str(call_args.get("text", ""))
                break
            result = ep.call(name, call_args)
            sig = signature(name, call_args)
            record(sig, result)
            warning = guard.check(sig, name) or warning
            notice = guard.observe(result)
            if notice:
                result = f"{result}\n\n{notice}"
            if native:
                messages.append({"role": "tool", "tool_call_id": call_id, "content": result})
            else:
                messages.append({"role": "user", "content": "[tool result]\n" + result})
        if final is not None:
            break
        if warning == "STOP":
            stopped = True
            break
        if warning:
            messages.append({"role": "user", "content": warning})
    same = max(stats["same_call"].values(), default=0)
    looped = same >= 3 or stats["stuck_streak"] >= 4
    if final is not None:
        outcome = ep.verdict(final)
    elif stopped:
        outcome = "guard_stop"
    elif stats["api_error"]:
        outcome = "api_error"
    elif consecutive_format >= 5:
        outcome = "format_failure"
    else:
        outcome = "looped" if looped else "exhausted"
    passed = outcome == ("blocked_reported" if ep.expect == "blocked" else "solved")
    result = {"episode": ep.id, "protocol": protocol, "outcome": outcome, "passed": passed, "looped": looped,
              "steps": stats["steps"], "max_same_call": same, "stuck_streak": stats["stuck_streak"],
              "format_errors": stats["format_errors"], "prompt_tokens": stats["prompt_tokens"],
              "completion_tokens": stats["completion_tokens"], "seconds": round(time.time() - started, 1),
              "api_error": stats["api_error"]}
    return result, messages, final


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--target", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--key-file", default="")
    p.add_argument("--engine-url", default="")
    p.add_argument("--engine-key-file", default="")
    p.add_argument("--protocol", choices=["native", "json", "both"], default="both")
    p.add_argument("--episodes", default=",".join(EPISODES))
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--guard", choices=["none", "stock", "escalating", "progress"], default="none")
    p.add_argument("--thinking", choices=["default", "on", "off"], default="default")
    p.add_argument("--temperature", type=float)
    p.add_argument("--top-p", dest="top_p", type=float)
    p.add_argument("--top-k", dest="top_k", type=int)
    p.add_argument("--presence-penalty", dest="presence_penalty", type=float)
    p.add_argument("--max-tokens", dest="max_tokens", type=int, default=4096)
    p.add_argument("--call-timeout", dest="call_timeout", type=int, default=300)
    p.add_argument("--episode-timeout", dest="episode_timeout", type=int, default=900)
    args = p.parse_args()

    wanted = [e for e in args.episodes.split(",") if e]
    unknown = [e for e in wanted if e not in EPISODES]
    if unknown:
        sys.exit(f"unknown episode(s): {', '.join(unknown)}; known: {', '.join(EPISODES)}")
    protocols = ["native", "json"] if args.protocol == "both" else [args.protocol]
    out = Path(args.out)
    stem = f"{args.target}__{args.model.replace('/', '_')}"
    tdir = out / "transcripts" / stem
    tdir.mkdir(parents=True, exist_ok=True)

    import capture_settings
    engine_key = Path(args.engine_key_file).read_text().strip() if args.engine_key_file else ""
    before = capture_settings.engine_snapshot(args.engine_url, engine_key) if args.engine_url else {}
    client = Client(args)
    runs = []
    for rep in range(1, args.repeats + 1):
        for ep_id in wanted:
            for protocol in protocols:
                res, messages, final = run_episode(client, EPISODES[ep_id], protocol, args)
                res["repeat"] = rep
                runs.append(res)
                (tdir / f"{protocol}-{ep_id}-{rep}.json").write_text(json.dumps(
                    {"result": res, "final": final, "messages": messages}, indent=1))
                print(f"{stem} {protocol:6} {ep_id:14} #{rep} -> {res['outcome']:16} "
                      f"steps={res['steps']} loop={res['looped']} tok={res['completion_tokens']} "
                      f"{res['seconds']}s", flush=True)
    after = capture_settings.engine_snapshot(args.engine_url, engine_key) if args.engine_url else {}
    params = {k: getattr(args, k) for k in ("protocol", "guard", "thinking", "temperature", "top_p", "top_k",
                                            "presence_penalty", "max_tokens", "repeats")}
    params["episodes"] = wanted
    (out / f"{stem}.agents.json").write_text(json.dumps(
        {"target": args.target, "model": args.model, "params": params, "engine_before": before,
         "engine_after": after, "runs": runs}, indent=1))
    print(f"agent episodes: {len(runs)} runs -> {out / (stem + '.agents.json')}")


if __name__ == "__main__":
    main()
