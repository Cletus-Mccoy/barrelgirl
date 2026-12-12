#!/usr/bin/env python3
"""Synthetic inputs of the utility test (barrelgirl card 40): one agent chat and one memory world, written for the bench.

The content is invented (a fictional operations engineer at a fictional company, fictional hosts and repositories, documentation
address ranges); the SHAPE is the real one: an Agent Zero history with user messages, agent JSON replies with tool calls and long
tool results, past the point where Agent Zero compacts a topic and cuts the memorize input; and a Honcho observation set with
knowledge updates, implications, contradictions and duplicates for the dream pass. Generation is deterministic (fixed seeds), and the
generated files are frozen in fixtures/utility: the bench reads the frozen files, never this module, so a change here only reaches
results through a new fixture hash.

usage: utility_synth.py OUT_DIR      write chat-ops.json, dream-world.json and (from OUT_DIR/graphify/*.md) graphify-chunks.json"""
import hashlib, json, os, random, re, sys

TS0 = "2026-03-02"


def user(text):
    return {"ai": False, "content": {"user_message": text}}


def agent(thoughts, headline, tool, args):
    return {"ai": True, "content": json.dumps({"thoughts": thoughts, "headline": headline, "tool_name": tool, "tool_args": args}, indent=4)}


def result(tool, text):
    return {"ai": False, "content": {"tool_name": tool, "tool_result": text}}


def sh(thoughts, headline, code):
    return agent(thoughts, headline, "code_execution_tool", {"runtime": "terminal", "session": 0, "reset": False, "code": code})


def journal(rnd, unit, n, start_h=1, fail_at=None, msg_ok="report batch written", msg_fail=None):
    out, m = [], 0
    for i in range(n):
        h, m = start_h + (i * 7) // 60, (i * 7) % 60
        ts = "Mar 0%d %02d:%02d:%02d" % (2 + i // 200, h % 24, m, rnd.randint(0, 59))
        if fail_at is not None and i in fail_at:
            out.append("%s rpt-02 %s[%d]: %s" % (ts, unit, 4000 + i, msg_fail))
        else:
            out.append("%s rpt-02 %s[%d]: %s rows=%d dur=%.2fs" % (ts, unit, 4000 + i, msg_ok, rnd.randint(900, 4000), rnd.uniform(0.4, 9.0)))
    return "\n".join(out)


def listing(rnd, base, n):
    rows = ["total %d" % (n * 8)]
    for i in range(n):
        rows.append("-rw-r----- 1 report report %8d Mar  %d %02d:%02d %s-%04d.csv.gz" % (rnd.randint(20000, 9000000), 1 + i % 28, rnd.randint(0, 23),
                                                                                       rnd.randint(0, 59), base, i))
    return "\n".join(rows)


def chat():
    rnd = random.Random(40)
    t1 = [user("Morning. The nightly report job on rpt-02 still runs from root's crontab at 03:00. Can you look at what it does and plan "
               "moving it to a systemd timer? Read only for now.")]
    t1 += [sh(["The user wants the cron job on rpt-02 inspected before any change.", "Start with the crontab and the script it calls."],
              "Reading the crontab on rpt-02", "ssh rpt-02 'sudo crontab -l; cat /opt/fernhill/bin/nightly-report.sh'")]
    t1 += [result("code_execution_tool", "0 3 * * * /opt/fernhill/bin/nightly-report.sh >> /var/log/fernhill/report.log 2>&1\n"
                  "#!/bin/bash\nset -e\nexport PGHOST=db-reports.fernhill.example\nexport PGDATABASE=reports\n"
                  "psql -f /opt/fernhill/sql/nightly.sql > /var/lib/fernhill/out/report-$(date +%F).csv\n"
                  "gzip -f /var/lib/fernhill/out/report-$(date +%F).csv\n/opt/fernhill/bin/upload-report.sh\n")]
    t1 += [agent(["The job runs psql, gzips the csv and uploads it.", "I can answer with a plan."], "Plan for the timer", "response",
                 {"text": "The job queries the reports database, gzips a CSV into /var/lib/fernhill/out and uploads it. Plan: a oneshot "
                          "service fl-report.service plus fl-report.timer with Persistent=true, then remove the crontab line."})]

    # topic 2: the long working topic that gets compacted
    t2 = [user("Go ahead and build it, but first: the backup job on the same host failed three nights in a row, check that too. "
               "If it needs a retention, keep 14 days, 30 is too long for that disk. Schedule the report at 02:30 UTC, not 03:00: the "
               "partner's upload window closes at 03:15. And as always, make the change through Ansible in the infra-config "
               "repository, never by hand on the server.")]
    t2 += [sh(["Two tasks: the backup failure and the timer.", "Look at the backup journal first; failures could block the timer change."],
              "Reading the backup journal", "ssh rpt-02 'journalctl -u fl-backup.service --since -4d --no-pager'")]
    t2 += [result("code_execution_tool", journal(rnd, "fl-backup", 400, fail_at={140, 141, 270, 271, 398, 399}, msg_ok="backup chunk stored",
                                                 msg_fail="ERROR: write failed: No space left on device (/var/backups)"))]
    t2 += [sh(["The backup fails with no space left on /var/backups.", "Check the disk usage and what fills it."], "Checking /var/backups",
              "ssh rpt-02 'df -h /var/backups; sudo ls -la /var/backups/reports | tail -n 120'")]
    t2 += [result("code_execution_tool", "Filesystem      Size  Used Avail Use% Mounted on\n/dev/sdb1       200G  200G     0 100% /var/backups\n"
                  + listing(rnd, "reports-dump", 250))]
    t2 += [sh(["The partition is full: backups since January are kept forever.", "There is no retention. Look for a retention setting in the role."],
              "Looking for a retention setting", "cd ~/src/infra-config && grep -rn retention roles/fl_backup/ || true; cat roles/fl_backup/defaults/main.yml")]
    t2 += [result("code_execution_tool", "roles/fl_backup/defaults/main.yml:4:# fl_backup_retention_days: unset keeps every dump\n---\n"
                  "fl_backup_target: /var/backups/reports\nfl_backup_schedule: '01:00'\n# fl_backup_retention_days: unset keeps every dump\n"
                  "fl_backup_compress: zstd\n")]
    t2 += [sh(["No retention is configured. The user asked for 14 days; 30 days would have freed about 120 GB but is too long for the disk.", "Set fl_backup_retention_days: 14 in the role defaults for rpt-02 and run the play in check mode."],
              "Setting the retention to 14 days", "cd ~/src/infra-config && sed -i 's/^# fl_backup_retention_days.*/fl_backup_retention_days: 14/' "
              "roles/fl_backup/defaults/main.yml && ansible-playbook site.yml -l rpt-02 --tags fl_backup --check --diff")]
    t2 += [result("code_execution_tool", "PLAY [reports] *****\nTASK [fl_backup : retention cron] *****\n--- before\n+++ after\n"
                  "+find /var/backups/reports -name '*.gz' -mtime +14 -delete\nchanged: [rpt-02]\n"
                  + "\n".join("ok: [rpt-02] => (item=%s)" % x for x in ["fl_backup : dirs", "fl_backup : user", "fl_backup : script", "fl_backup : unit"] * 12)
                  + "\nPLAY RECAP *****\nrpt-02 : ok=49 changed=1 unreachable=0 failed=0")]
    t2 += [sh(["Check mode shows only the retention task changes.", "Apply it, then confirm the free space after the cleanup ran."], "Applying the retention",
              "cd ~/src/infra-config && ansible-playbook site.yml -l rpt-02 --tags fl_backup && ssh rpt-02 'sudo systemctl start fl-backup-retention && df -h /var/backups'")]
    t2 += [result("code_execution_tool", "PLAY RECAP *****\nrpt-02 : ok=49 changed=1 unreachable=0 failed=0\n"
                  "Filesystem      Size  Used Avail Use% Mounted on\n/dev/sdb1       200G   61G  139G  31% /var/backups")]
    t2 += [sh(["Retention works: 139G free.", "Now the timer. Check the database version the report SQL expects, the user mentioned 15 last week."],
              "Checking the database version", "psql -h db-reports.fernhill.example -d reports -Atc 'select version()'")]
    t2 += [result("code_execution_tool", "PostgreSQL 16.4 on x86_64-pc-linux-gnu, compiled by gcc 12.2.0, 64-bit")]
    t2 += [sh(["The reports database runs PostgreSQL 16, not 15.", "The SQL uses nothing version specific. Write the timer and service into the fl_report role."],
              "Writing fl-report.timer", "cd ~/src/infra-config && cat roles/fl_report/templates/fl-report.timer.j2 roles/fl_report/templates/fl-report.service.j2")]
    t2 += [result("code_execution_tool", "[Unit]\nDescription=Fernhill nightly report\n[Timer]\nOnCalendar=*-*-* 03:00:00 UTC\nPersistent=true\n"
                  "[Install]\nWantedBy=timers.target\n---\n[Unit]\nDescription=Fernhill nightly report\n[Service]\nType=oneshot\nUser=report\n"
                  "ExecStart=/opt/fernhill/bin/nightly-report.sh\n")]
    t2 += [sh(["The template still says 03:00; the user wants 02:30 UTC because the partner upload window closes at 03:15.", "Change OnCalendar, remove the crontab line in the same play, apply."],
              "Moving the timer to 02:30 UTC", "cd ~/src/infra-config && sed -i 's/03:00:00 UTC/02:30:00 UTC/' roles/fl_report/templates/fl-report.timer.j2 && "
              "ansible-playbook site.yml -l rpt-02 --tags fl_report --diff")]
    t2 += [result("code_execution_tool", "TASK [fl_report : timer] *****\n-OnCalendar=*-*-* 03:00:00 UTC\n+OnCalendar=*-*-* 02:30:00 UTC\nchanged: [rpt-02]\n"
                  "TASK [fl_report : remove legacy crontab] *****\nchanged: [rpt-02]\nPLAY RECAP *****\nrpt-02 : ok=31 changed=3 unreachable=0 failed=0")]
    t2 += [sh(["Verify the timer is scheduled and do one manual run with a test marker to see the log line."], "Verifying the timer",
              "ssh rpt-02 'systemctl list-timers fl-report.timer --no-pager; sudo FL_TEST_MARKER=ZEBRA-7731 systemctl start fl-report.service; "
              "journalctl -u fl-report.service -n 80 --no-pager; ls -la /tmp/fl-report-8841.log'")]
    t2 += [result("code_execution_tool", "NEXT                        LEFT     LAST PASSED UNIT            ACTIVATES\n"
                  "Wed 2026-03-04 02:30:00 UTC 15h left n/a  n/a    fl-report.timer fl-report.service\n"
                  + journal(rnd, "fl-report", 200, start_h=11) + "\n-rw-r--r-- 1 report report 181 Mar 03 11:42 /tmp/fl-report-8841.log")]
    t2 += [agent(["Both done: retention 14 days freed 139G, report runs from fl-report.timer at 02:30 UTC.", "Report back."], "Done", "response",
                 {"text": "Backups failed because /var/backups was full; retention is now 14 days through the fl_backup role and 139 GB are free. "
                          "The report runs from fl-report.timer at 02:30 UTC (PostgreSQL 16 backend), the crontab line is gone. All through infra-config."})]

    t3 = [user("Thanks. For the record, I'm Dana Okafor, I run infrastructure at Fernhill Labs. Two standing rules: timestamps in our logs are "
               "always UTC in ISO 8601, and rpt-02 is never rebooted during business hours, 08:00 to 18:00 CET. Pages go to the "
               "ops-pager room on Matrix. Also, I said Postgres 15 last week, that was wrong, the reports database is on 16.")]
    t3 += [sh(["Dana states durable rules. The log format of nightly-report.sh uses local time; check it."], "Checking the log timestamp format",
              "ssh rpt-02 'tail -n 60 /var/log/fernhill/report.log'")]
    t3 += [result("code_execution_tool", journal(rnd, "nightly-report", 150, start_h=3))]
    t3 += [agent(["The log uses syslog style local timestamps, not ISO 8601 UTC.", "Propose the change, do not apply it yet."], "Log format", "response",
                 {"text": "The report log uses local syslog timestamps. I can switch it to ISO 8601 UTC in the fl_report role; say the word."})]
    return t1 + t2 + t3, {"topics": [len(t1), len(t2), len(t3)]}


def dream_world():
    rnd = random.Random(41)
    obs, msgs = [], []
    def add(i, day, text):
        obs.append({"id": i, "level": "explicit", "created_at": "2026-03-%02d %02d:%02d:00" % (day, rnd.randint(8, 20), rnd.randint(0, 59)), "content": text})
    # knowledge updates: the old one is outdated, the new one stays
    add("obs_u1a", 2, "kestrel holds the weekly platform sync on Tuesdays at 10:00")
    add("obs_u1b", 9, "kestrel moved the weekly platform sync to Thursdays at 14:00")
    add("obs_u2a", 3, "kestrel's team deploys with Jenkins pipelines")
    add("obs_u2b", 11, "kestrel's team replaced Jenkins with Forgejo Actions for all deploys")
    add("obs_u3a", 4, "kestrel lives in Rotterdam")
    add("obs_u3b", 12, "kestrel moved from Rotterdam to Ghent in March")
    # implications: premises that imply a conclusion nobody wrote down
    add("obs_i1a", 5, "kestrel is the on-call lead for the payments cluster")
    add("obs_i1b", 6, "the payments cluster runs on Kubernetes 1.33")
    add("obs_i2a", 5, "kestrel has two daughters, aged 6 and 9")
    add("obs_i3a", 7, "kestrel reviews every Terraform change before it is applied")
    add("obs_i3b", 7, "all of kestrel's company's cloud infrastructure is defined in Terraform")
    # contradictions: cannot both be true and are not an update over time
    add("obs_c1a", 8, "kestrel says he never drinks coffee")
    add("obs_c1b", 8, "kestrel says he drinks three espressos every morning")
    # duplicates
    add("obs_d1a", 6, "kestrel prefers written design documents over meetings")
    add("obs_d1b", 10, "kestrel prefers written design documents over meetings")
    fillers = ["kestrel uses Neovim as editor", "kestrel writes Go for internal tools", "kestrel runs a Grafana dashboard for error budgets",
               "kestrel cycles to the office", "kestrel mentors two junior engineers", "kestrel keeps runbooks in a git repository",
               "kestrel asked for a summary of the incident review", "kestrel likes short status updates", "kestrel reads release notes before upgrades",
               "kestrel uses a YubiKey for SSH", "kestrel plays chess online in the evening", "kestrel speaks Dutch and English",
               "kestrel tracks his work on a kanban board", "kestrel schedules focus time on Friday mornings", "kestrel follows the SRE book's error budget policy",
               "kestrel's laptop runs Fedora", "kestrel avoids deploys on Fridays after 15:00", "kestrel organises a monthly game day",
               "kestrel archives old tickets every quarter", "kestrel prefers metrics in UTC"]
    for k, f in enumerate(fillers):
        add("obs_f%02d" % k, 2 + k % 12, f)
    obs.sort(key=lambda o: o["created_at"])
    for k, (who, text) in enumerate([("kestrel", "we moved the platform sync to Thursday afternoon, Tuesday clashed with the release train"),
                                      ("kestrel", "Jenkins is gone, every deploy goes through Forgejo Actions now"),
                                      ("kestrel", "the move to Ghent is done, the commute by bike is twenty minutes"),
                                      ("assistant", "noted, I will put the sync on Thursday at 14:00"),
                                      ("kestrel", "I'm on call for payments again this week, the cluster upgrade to 1.33 went fine"),
                                      ("kestrel", "honestly I never touch coffee"), ("kestrel", "third espresso already, long morning")]):
        msgs.append({"id": "msg_%02d" % k, "peer": who, "created_at": "2026-03-%02d 09:%02d:00" % (8 + k, k * 3), "content": text})
    expect = {
        "updates": [{"old": "obs_u1a", "new": "obs_u1b", "keywords": [["thursday"]]},
                    {"old": "obs_u2a", "new": "obs_u2b", "keywords": [["forgejo"]]},
                    {"old": "obs_u3a", "new": "obs_u3b", "keywords": [["ghent"]]}],
        "implications": [{"premises": ["obs_i1a", "obs_i1b"], "keywords": [["kubernetes"], ["k8s"]]},
                         {"premises": ["obs_i2a"], "keywords": [["parent"], ["father"], ["school"]]},
                         {"premises": ["obs_i3a", "obs_i3b"], "keywords": [["infrastructure"], ["cloud"]]}],
        "contradictions": [{"ids": ["obs_c1a", "obs_c1b"], "keywords": [["contradict"], ["conflict"], ["inconsistent"]]}],
        "duplicates": [["obs_d1a", "obs_d1b"]],
    }
    return {"observee": "kestrel", "peer_card": ["IDENTITY: Name: Kestrel", "ATTRIBUTE: Location: Rotterdam", "ATTRIBUTE: Tool: Jenkins"],
            "observations": obs, "messages": msgs, "expect": expect}


# ---------------------------------------------------------------- graphify chunks from the public documents
# The consumer splits a markdown file over SPLIT_MAX_BYTES at headings into parts (the deployment's split step), then graphify packs
# parts into chunks of at most TOKEN_BUDGET estimated tokens and wraps every part like graphify/llm.py _read_files does.
SPLIT_MAX_BYTES, TOKEN_BUDGET, FILE_CHAR_CAP = 4000, 6000, 20000
HEADING = re.compile(r"^(#{1,3})\s+\S")
FENCE = re.compile(r"^\s*(```|~~~)")
SENTINELS = re.compile(r"</?untrusted_source\b[^>]*>|<\|[A-Za-z0-9_.\-]{1,64}\|>|<<SYS>>|<</SYS>>|\[/?(?:INST|SYSTEM)\]"
                       r"|^\s*###?\s*(?:system|instruction)s?\s*:?\s*$", re.I | re.M)


def _cut_points(lines):
    pts, fence = [], False
    for i, line in enumerate(lines):
        if FENCE.match(line):
            fence = not fence
        if i == 0:
            continue
        pts.append((i, 2 if fence else 0 if HEADING.match(line) else 1 if not lines[i - 1].strip() and line.strip() else 2))
    return pts


def _size(lines, x, y):
    return sum(len(l.encode("utf-8")) for l in lines[x:y])


def split_doc(text, name, max_bytes=SPLIT_MAX_BYTES):
    lines = text.splitlines(keepends=True)
    if len(text.encode("utf-8")) <= max_bytes:
        return [text]
    pts, ranges, start, n = _cut_points(lines), [], 0, len(lines)
    while start < n:
        if _size(lines, start, n) <= max_bytes:
            ranges.append((start, n)); break
        acc = 0
        for i in range(start, n):
            acc += len(lines[i].encode("utf-8"))
            if acc > max_bytes and i > start:
                break
        limit, best, pick = i, {}, None
        for idx, rank in pts:
            if start < idx <= limit:
                best[rank] = idx
        for rank in (0, 1, 2):
            c = best.get(rank)
            if c is not None and (rank == 2 or _size(lines, start, c) >= max_bytes // 3):
                pick = c; break
        pick = pick or (limit if limit > start else start + 1)
        ranges.append((start, pick)); start = pick
    title = next((re.match(r"^#\s+(.*\S)", l).group(1) for l in lines if re.match(r"^#\s+(.*\S)", l)), name[:-3])
    parts = []
    for k, (x, y) in enumerate(ranges, 1):
        body = "".join(lines[x:y])
        if k > 1:
            ctx = next((lines[j].lstrip("#").strip() for j in range(x - 1, -1, -1) if HEADING.match(lines[j])), "")
            body = "<!-- part %d of %d of %s: %s%s -->\n\n" % (k, len(ranges), name, title, (" / " + ctx) if ctx and ctx != title else "") + body
        parts.append(body if body.endswith("\n") else body + "\n")
    return parts


def wrap(rel, content):
    content = content[:FILE_CHAR_CAP]
    digest = hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()
    safe = SENTINELS.sub(lambda m: m.group(0)[0] + "​" + m.group(0)[1:], content)
    return '<untrusted_source path="%s" sha256="%s">\n%s\n</untrusted_source>' % (rel, digest, safe)


def graphify_chunks(docs_dir, doc_ids):
    chunks = []
    for doc in doc_ids:
        name = doc + ".md"
        with open(os.path.join(docs_dir, name), encoding="utf-8") as f:
            parts = split_doc(f.read(), name)
        units = [("docs/%s.part-%02d.md" % (doc, k) if len(parts) > 1 else "docs/" + name, p) for k, p in enumerate(parts, 1)]
        cur, size = [], 0
        for rel, p in units:
            t = len(p) // 4
            if cur and size + t > TOKEN_BUDGET:
                chunks.append(cur); cur, size = [], 0
            cur.append((rel, p)); size += t
        if cur:
            chunks.append(cur)
        chunks = [c if isinstance(c, dict) else {"doc": doc, "paths": [r for r, _ in c], "user": "\n\n".join(wrap(r, p) for r, p in c)} for c in chunks]
    for k, c in enumerate(chunks, 1):
        c["id"] = "chunk-%02d" % k
    return {"id": "graphify-peps", "split_max_bytes": SPLIT_MAX_BYTES, "token_budget": TOKEN_BUDGET, "chunks": chunks}


def main(argv=None):
    out = (argv or sys.argv[1:] or ["."])[0]
    os.makedirs(out, exist_ok=True)
    c, meta = chat()
    with open(os.path.join(out, "chat-ops.json"), "w") as f:
        json.dump({"format": "agent-zero history: messages with ai flag and content (str or dict)", "topics": meta["topics"], "messages": c}, f, indent=1)
    with open(os.path.join(out, "dream-world.json"), "w") as f:
        json.dump(dream_world(), f, indent=1)
    docs = os.path.join(out, "graphify")
    if os.path.isdir(docs):
        ids = sorted(fn[:-3] for fn in os.listdir(docs) if fn.endswith(".md"))
        with open(os.path.join(out, "graphify-chunks.json"), "w") as f:
            json.dump(graphify_chunks(docs, ids), f, indent=1)


if __name__ == "__main__":
    main()
