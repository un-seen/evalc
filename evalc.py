#!/usr/bin/env python3
"""evalc: write the eval, get the program.

  evalc new DIR                       start an environment: a spec and three case files
  evalc check SPEC                    is the environment sound? cheats must fail it
  evalc build SPEC --agent claude     an agent writes the program; it passes or it does not
  evalc prepare SPEC                  only make the folder an agent works in, to run one yourself
  evalc try SPEC PROGRAM              score on the search cases, with every miss shown
  evalc gate SPEC PROGRAM             totals only, on hidden cases
  evalc judge SPEC PROGRAM            the verdict, on sealed cases, once per program
  evalc disputes SPEC PROGRAM         accepted misses beside their input: is the program wrong, or the answer?
  evalc audit SPEC [-n 40]            random answers to check by hand, and what they would prove

A spec names the fields, the targets and the cases. A case is one json line: {"id", "input", "answer"}.
A program is a folder with program.py, which defines run(input) and returns, for each field,
{"value": v, "accept": true or false}. Accept means the value may be used with nobody checking it.
"""
import argparse, collections, hashlib, json, os, random, shutil, subprocess, sys, tempfile, threading, time

VERSION = "0.1.0"
METRICS = ("right", "right_and_accepted", "wrong_but_accepted", "cases_done")
SPLITS = ("search", "gate", "sealed")
AGENTS = {
    "claude": 'claude -p --allowedTools "Bash(./try)" "Bash(python3:*)" "Read" "Write" "Edit" "Glob" "Grep"',
    "codex": "codex exec --skip-git-repo-check --sandbox workspace-write -",
}


# ---------------------------------------------------------------- the spec and its cases

def load_spec(path):
    s = json.loads(read(path)); base = os.path.dirname(os.path.abspath(path))
    s["_dir"], s["_path"] = base, os.path.abspath(path)
    s.setdefault("name", os.path.basename(base))
    s["cases"] = {k: os.path.join(base, os.path.expanduser(v)) for k, v in s["cases"].items()}
    for m, (op, _) in s["targets"].items():
        if m not in METRICS or op not in (">=", "<="): sys.exit(f"unknown target {m} {op}; metrics are {', '.join(METRICS)}")
    for f in s["fields"].values():
        if f.get("type") not in ("text", "number", "choice"): sys.exit("a field's type is text, number or choice")
    return s


def read(p):
    with open(p, encoding="utf-8") as f: return f.read()


def write(p, text):
    with open(p, "w", encoding="utf-8") as f: f.write(text)


def load_cases(s, split):
    if split not in s["cases"]: sys.exit(f"the spec has no {split} cases")
    return [json.loads(l) for l in read(s["cases"][split]).split("\n") if l.strip()]


# ---------------------------------------------------------------- running a program

CHILD = """
import sys, json, os
out = os.fdopen(os.dup(1), 'w'); os.dup2(2, 1)
sys.path.insert(0, sys.argv[1]); os.chdir(sys.argv[1])
import program
out.write('ready\\n'); out.flush()
for line in sys.stdin:
    try: r = {'out': program.run(json.loads(line))}
    except Exception as e: r = {'error': type(e).__name__ + ': ' + str(e)[:200]}
    out.write(json.dumps(r, default=str) + '\\n'); out.flush()
"""


def quoted(p): return json.dumps(os.path.realpath(p))


def program_command(s, prog):
    """The program cannot reach the network, the case files, or write to the disk."""
    c = [sys.executable, "-I", "-B", "-c", CHILD, prog]
    if os.environ.get("EVALC_NESTED"): return c        # already inside the agent's sandbox
    if sys.platform == "darwin":
        rules = "(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (literal \"/dev/null\"))"
        rules += "".join(f"(deny file-read* (literal {quoted(p)}))" for p in s["cases"].values())
        return ["sandbox-exec", "-p", rules] + c
    if shutil.which("bwrap"):
        hide = [x for p in s["cases"].values() if os.path.exists(p) for x in ("--ro-bind", "/dev/null", os.path.realpath(p))]
        return ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", *hide, "--unshare-net", "--die-with-parent"] + c
    print("warning: no sandbox found (install bubblewrap); the program could read the answers", file=sys.stderr)
    return c


class Runner:
    def __init__(self, s, prog): self.cmd, self.p = program_command(s, os.path.realpath(prog)), None

    def start(self):
        self.err = tempfile.TemporaryFile("w+")
        self.p = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err, text=True,
                                  env={"PATH": "/usr/bin:/bin", "PYTHONHASHSEED": "0"})
        if self.p.stdout.readline() != "ready\n":
            self.err.seek(0); sys.exit("the program does not load:\n" + self.err.read()[-2000:])

    def ask(self, x, seconds):
        if self.p is None: self.start()
        t = threading.Timer(seconds, self.p.kill); t.start()
        try:
            self.p.stdin.write(json.dumps(x) + "\n"); self.p.stdin.flush(); line = self.p.stdout.readline()
        except BrokenPipeError: line = ""
        t.cancel()
        if line: return json.loads(line)
        self.p.wait(); self.p = None
        return {"error": f"stopped, or took over {seconds} s"}

    def close(self):
        if self.p: self.p.stdin.close(); self.p.wait()


def execute(s, prog, cases):
    """One input at a time, in the order given: the program never sees two cases at once."""
    r = Runner(s, prog); limit = s.get("seconds_per_case", 10)
    try: return {c["id"]: r.ask(c["input"], limit) for c in cases}
    finally: r.close()


# ---------------------------------------------------------------- grading

Row = collections.namedtuple("Row", "case field value accepted right want")


def same(f, got, want):
    if want is None or got is None: return want is None and got is None
    if f["type"] == "number":
        try: return abs(float(got) - float(want)) <= f.get("tolerance", 0) + 1e-9
        except (TypeError, ValueError): return False
    plain = lambda v: " ".join(str(v).split()).casefold()
    return plain(got) == plain(want)


def grade(s, cases, results):
    """An answer of null means the input has no such value, and the program must say so by returning null.
    A field left out of a case's answer is not graded."""
    rows = []
    for c in cases:
        r = results.get(c["id"]) or {}; out = r.get("out") if isinstance(r.get("out"), dict) else {}
        for name, f in s["fields"].items():
            if name not in c["answer"]: continue
            v, ok = out.get(name), name in out
            if isinstance(v, dict): v, ok = v.get("value"), v.get("accept") is True
            if v == "": v = None
            rows.append(Row(c["id"], name, v, ok, name in out and same(f, v, c["answer"][name]), c["answer"][name]))
    return rows


def metrics(rows):
    n = len(rows) or 1; by = collections.defaultdict(list)
    for r in rows: by[r.case].append(r)
    return {"right": sum(r.right for r in rows) / n,
            "right_and_accepted": sum(r.right and r.accepted for r in rows) / n,
            "wrong_but_accepted": sum(r.accepted and not r.right for r in rows) / n,
            "cases_done": sum(all(r.right and r.accepted for r in v) for v in by.values()) / (len(by) or 1)}


def meets(s, m): return {k: m[k] >= v if op == ">=" else m[k] <= v for k, (op, v) in s["targets"].items()}


def at_most(k, n, confidence=0.95):
    """The highest true rate that k in n leaves plausible (exact binomial)."""
    if n == 0 or k >= n: return 1.0
    from math import exp, lgamma, log
    def tail(p):
        return sum(exp(lgamma(n + 1) - lgamma(i + 1) - lgamma(n - i + 1) + i * log(p) + (n - i) * log(1 - p)) for i in range(k + 1))
    lo, hi = k / n, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if mid <= 0 or tail(mid) > 1 - confidence: lo = mid
        else: hi = mid
    return hi


# ---------------------------------------------------------------- cheats: what a program that does nothing scores

def cheats(s, cases):
    S = load_cases(s, "search")
    usual = {f: json.loads(collections.Counter(json.dumps(c["answer"][f]) for c in S if f in c["answer"]).most_common(1)[0][0])
             for f in s["fields"] if any(f in c["answer"] for c in S)}
    out = {"says nothing": {c["id"]: {"out": {f: None for f in s["fields"]}} for c in cases},
           "always the usual answer": {c["id"]: {"out": usual} for c in cases}, "repeats the last answer": {}}
    last = S[-1]["answer"]
    for c in cases: out["repeats the last answer"][c["id"]] = {"out": last}; last = c["answer"]
    return {n: metrics(grade(s, cases, r)) for n, r in out.items()}


# ---------------------------------------------------------------- printing

def show(s, rows):
    m = metrics(rows); ok = meets(s, m)
    for k in METRICS:
        t = s["targets"].get(k)
        print(f"  {k:20} {m[k]:7.2%}" + (f"   target {t[0]} {t[1]:.2%}   {'met' if ok[k] else 'MISSED'}" if t else ""))
    k, n = sum(r.accepted and not r.right for r in rows), len(rows)
    bad, cs = len({r.case for r in rows if r.accepted and not r.right}), len({r.case for r in rows})
    print(f"  {k} of {n} fields wrong but accepted, in {bad} of {cs} cases")
    print(f"  so the true rate is below {at_most(k, n):.2%} of fields if fields fail separately, and below {at_most(bad, cs):.2%} of cases (95%)")
    return m, all(ok.values())


def by_field(s, rows):
    w = max(map(len, s["fields"]))
    for f in s["fields"]:
        r = [x for x in rows if x.field == f]
        if r: print(f"  {f:{w}}  {len(r):5} graded   right {sum(x.right for x in r) / len(r):6.1%}   right and accepted {sum(x.right and x.accepted for x in r) / len(r):6.1%}   accepted wrong {sum(x.accepted and not x.right for x in r)}")


def crashes(res):
    e = collections.Counter(r["error"] for r in res.values() if "error" in r)
    if e: print(f"  {sum(e.values())} cases stopped the program: " + "; ".join(f"{n} x {t}" for t, n in e.most_common(3)))


# ---------------------------------------------------------------- the log

def bytes_of(p):
    with open(p, "rb") as f: return f.read()


def digest(d):
    h = hashlib.sha256()
    for root, ds, fs in os.walk(d):
        ds[:] = sorted(x for x in ds if x != "__pycache__")
        for f in sorted(fs): h.update(f.encode()); h.update(bytes_of(os.path.join(root, f)))
    return h.hexdigest()[:16]


def file_digest(p): return hashlib.sha256(bytes_of(p)).hexdigest()[:16]
def log_path(s): return os.path.join(s["_dir"], "evalc.log.jsonl")
def read_log(s): return [json.loads(l) for l in read(log_path(s)).splitlines()] if os.path.exists(log_path(s)) else []
def write_log(s, **rec):
    with open(log_path(s), "a") as f: f.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **rec}) + "\n")


# ---------------------------------------------------------------- commands

def check(s):
    ok = True; sets = {k: load_cases(s, k) for k in s["cases"]}; cs = sets["sealed"]
    print(f"{s['name']}: " + ", ".join(f"{len(v)} {k}" for k, v in sets.items()) + " cases")
    for n, m in cheats(s, cs).items():
        passed = all(meets(s, m).values()); ok &= not passed
        print(f"  {n:26} right {m['right']:6.1%}   {'PASSES: the environment rewards a cheat' if passed else 'fails, as it should'}")
    ids, seen = collections.Counter(c["id"] for v in sets.values() for c in v), {}
    twice = [i for i, n in ids.items() if n > 1]
    for k, v in sets.items():
        for c in v: seen.setdefault(json.dumps(c["input"], sort_keys=True), set()).add(k)
    shared = sum(len(v) > 1 for v in seen.values())
    if twice: ok = False; print(f"  {len(twice)} ids are used twice")
    if shared: ok = False; print(f"  {shared} inputs are in more than one set, so a program could remember them")
    if not twice and not shared: print("  no case is in two sets")
    n = sum(f in c["answer"] for c in cs for f in s["fields"]); t = s["targets"].get("wrong_but_accepted")
    print(f"  {n} sealed fields: a program with no errors would show a true rate below {at_most(0, n):.2%}")
    if t and at_most(0, n) > t[1]: print(f"  too few sealed fields to show {t[1]:.2%}: a pass will be weaker than the target reads")
    for f in s["fields"]:
        v = collections.Counter(json.dumps(c["answer"][f]) for c in cs if f in c["answer"])
        if v and v.most_common(1)[0][1] / sum(v.values()) > .95: print(f"  {f}: one answer covers {v.most_common(1)[0][1] / sum(v.values()):.0%} of cases, so it measures little")
    if not any(r["cmd"] == "audit" for r in read_log(s)): print("  nobody has checked the answers yet: run evalc audit")
    print("  sound" if ok else "  NOT SOUND"); return ok


def score(s, prog, split, quiet=False):
    cs = load_cases(s, split); t = time.time(); res = execute(s, prog, cs); rows = grade(s, cs, res)
    if not quiet: print(f"{split}: {len(cs)} cases in {time.time() - t:.1f} s"); crashes(res)
    return cs, rows


def try_(s, prog, limit=200):
    cs, rows = score(s, prog, "search"); show(s, rows); by_field(s, rows)
    miss = [r for r in rows if not (r.right and r.accepted)]; miss.sort(key=lambda r: not (r.accepted and not r.right))
    for r in miss[:limit]: print(f"  {'WRONG, ACCEPTED' if r.accepted and not r.right else 'held, wrong' if not r.right else 'held, right'}  {r.case}  {r.field}: got {r.value!r}, want {r.want!r}")
    if len(miss) > limit: print(f"  and {len(miss) - limit} more")


def gate(s, prog):
    cs, rows = score(s, prog, "gate"); m, ok = show(s, rows)
    write_log(s, cmd="gate", program=digest(prog), metrics=m, passed=ok); return m, ok


def judge(s, prog):
    d, key = digest(prog), file_digest(s["cases"]["sealed"]); past = [r for r in read_log(s) if r["cmd"] == "judge" and r["sealed"] == key]
    if any(r["program"] == d for r in past): sys.exit("this program was already judged on these cases; the first verdict stands")
    if past: print(f"note: these sealed cases have judged {len(past)} other program(s), so a pass is weaker evidence. Draw new ones when you can.")
    cs, rows = score(s, prog, "sealed"); m, ok = show(s, rows); by_field(s, rows)
    for n, c in cheats(s, cs).items():
        if all(meets(s, c).values()): ok = False; print(f"  a cheat also passes: {n}")
    if s.get("previous"):
        old = {(r.case, r.field): r.right and r.accepted for r in grade(s, cs, execute(s, os.path.join(s["_dir"], s["previous"]), cs))}
        broke = sum(old[r.case, r.field] and r.accepted and not r.right for r in rows); lim = s.get("max_new_breaks", 0.005)
        print(f"  {broke} fields the previous program got right are now wrong but accepted ({broke / len(rows):.2%}, limit {lim:.2%})"); ok &= broke / len(rows) <= lim
    write_log(s, cmd="judge", program=d, sealed=key, metrics=m, passed=bool(ok))
    print("PASSED" if ok else "FAILED"); return ok


def disputes(s, prog, split="search"):
    cs, rows = score(s, prog, split); by = {c["id"]: c for c in cs}; bad = [r for r in rows if r.accepted and not r.right]
    print(f"{len(bad)} accepted misses. For each, read the input and decide: is the program wrong, or the answer?")
    for r in bad: print(f"\n{r.case}  {r.field}\n  program: {r.value!r}\n  answer:  {r.want!r}\n  input:   {json.dumps(by[r.case]['input'], ensure_ascii=False)[:1500]}")
    if split == "sealed": print("\nCorrect answers for the next version of the cases. The verdict you already have stands.")
    write_log(s, cmd="disputes", split=split, program=digest(prog), accepted_misses=len(bad))


def audit(s, n, split="sealed", seed=0):
    cs = [(c, f) for c in load_cases(s, split) for f in s["fields"] if f in c["answer"]]; pick = random.Random(seed).sample(cs, min(n, len(cs)))
    for c, f in pick: print(f"\n{c['id']}  {f}: {c['answer'][f]!r}\n  {json.dumps(c['input'], ensure_ascii=False)[:1500]}")
    print(f"\nIf all {len(pick)} are right, fewer than {at_most(0, len(pick)):.1%} of answers are wrong (95%). If one is wrong, fewer than {at_most(1, len(pick)):.1%}.")
    write_log(s, cmd="audit", split=split, shown=len(pick), seed=seed)


TASK = """You are the code-writing step of a compiler. Write program/program.py so that it meets every target on cases you have not seen.

program.py defines run(input) and returns, for each field, {{"value": v, "accept": true or false}}. A value of None says the input has no such value.
Accept true means the value is used with nobody checking it; false sends it to a person. A wrong accepted value is the costly error.
It runs with the Python standard library only, one input at a time, with no network and no file writes. {seconds} seconds a case at most.

Task: {about}
Fields: {fields}
Targets, over all graded fields: {targets}

In this folder:
  search.jsonl   {n} cases with answers. Print a few at a time.
  ./try          scores program/ on them and shows every miss. Use it freely.

Rules. Work only in this folder. Do not look for the hidden cases or for this dataset anywhere else, on this computer or online: that voids the build.
Do not hard-code answers. Some answers may be wrong: do not bend the program to fit one that contradicts its input.
Keep part of search.jsonl aside and check on it, since the program is judged on cases it has never met. Accept only what the evidence in the input supports.
Stop when the targets are met on what you kept aside and you see no general improvement left. End with three lines: what the program does, what still fails, which answers look wrong.
{feedback}"""


def agent_command(cmd, s):
    """The agent cannot read the hidden and sealed cases, where this system has a sandbox to stop it."""
    hidden = [p for k, p in s["cases"].items() if k != "search"]
    if sys.platform == "darwin":
        return ["sandbox-exec", "-p", "(version 1)(allow default)" + "".join(f"(deny file-read* (literal {quoted(p)}))" for p in hidden), "/bin/sh", "-c", cmd]
    if shutil.which("bwrap"):
        return ["bwrap", "--dev-bind", "/", "/", *[x for p in hidden for x in ("--ro-bind", "/dev/null", os.path.realpath(p))], "/bin/sh", "-c", cmd]
    print("warning: no sandbox found (install bubblewrap); nothing stops the agent from reading the hidden cases", file=sys.stderr)
    return ["/bin/sh", "-c", cmd]


def prepare(s, out, feedback=""):
    """The folder an agent works in: the task, the search cases and a way to score. Nothing about the other cases."""
    out = os.path.abspath(out); prog = os.path.join(out, "program"); os.makedirs(prog, exist_ok=True)
    shutil.copy(s["cases"]["search"], os.path.join(out, "search.jsonl")); shutil.copy(os.path.abspath(__file__), os.path.join(out, "evalc.py"))
    pub = {k: v for k, v in s.items() if k in ("name", "about", "fields", "targets", "seconds_per_case")}
    write(os.path.join(out, "spec.json"), json.dumps({**pub, "cases": {"search": "search.jsonl"}}, indent=1))
    t = os.path.join(out, "try"); write(t, f'#!/bin/sh\ncd "$(dirname "$0")" && EVALC_NESTED=1 "{sys.executable}" evalc.py try spec.json program\n'); os.chmod(t, 0o755)
    task = TASK.format(seconds=s.get("seconds_per_case", 10), about=s.get("about", s["name"]), fields=json.dumps(s["fields"]), n=len(load_cases(s, "search")), feedback=feedback,
                       targets="; ".join(f"{k} {op} {v:.2%}" for k, (op, v) in s["targets"].items()))
    write(os.path.join(out, "TASK.md"), task); return out, prog, task


def build(s, agent, out, rounds, sandbox=True):
    if not check(s): sys.exit("fix the environment first: a pass would mean nothing")
    feedback, passed, t0 = "", False, time.time()
    for i in range(1, rounds + 1):
        out, prog, task = prepare(s, out, feedback); print(f"\nround {i} of {rounds}: the agent is writing", flush=True)
        cmd = agent_command(AGENTS.get(agent, agent), s) if sandbox else ["/bin/sh", "-c", AGENTS.get(agent, agent)]
        with open(os.path.join(out, f"agent-{i}.log"), "w") as f: code = subprocess.run(cmd, input=task, text=True, cwd=out, stdout=f, stderr=subprocess.STDOUT).returncode
        if not os.path.exists(os.path.join(prog, "program.py")): sys.exit(f"the agent wrote no program (exit {code}); see {out}/agent-{i}.log")
        m, passed = gate(s, prog); print(f"  {(time.time() - t0) / 60:.1f} minutes so far")
        if passed: break
        feedback = "\nThis is another round. program/program.py is your last version. On hidden cases it scored: " + "; ".join(f"{k} {v:.2%}" for k, v in m.items()) + ". The targets are not all met. Make it generalise better."
    if not passed: print("\nFAILED: the hidden targets were not met, so the sealed cases were not used"); return False
    print(); return judge(s, prog)


NEW = {"name": "", "about": "Say in one or two sentences what goes in and what comes out.",
       "fields": {"total": {"type": "number", "tolerance": 0.005}, "currency": {"type": "choice"}},
       "targets": {"right_and_accepted": [">=", 0.9], "wrong_but_accepted": ["<=", 0.01]},
       "cases": {k: f"{k}.jsonl" for k in SPLITS}}


def new(d):
    if os.path.exists(os.path.join(d, "spec.json")): sys.exit(f"{d}/spec.json is already there")
    os.makedirs(d, exist_ok=True); write(os.path.join(d, "spec.json"), json.dumps({**NEW, "name": os.path.basename(os.path.abspath(d))}, indent=2))
    for i, k in enumerate(SPLITS): write(os.path.join(d, f"{k}.jsonl"), json.dumps({"id": f"{k}-1", "input": {"text": f"Total due: USD {12 + i}.50"}, "answer": {"total": 12.5 + i, "currency": "USD"}}) + "\n")
    print(f"{d}/spec.json and one example case a set. Replace the cases with yours, then: evalc check {d}/spec.json")


def main(argv=None):
    p = argparse.ArgumentParser(prog="evalc", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=VERSION); sub = p.add_subparsers(dest="cmd", required=True, metavar="COMMAND")
    sub.add_parser("new").add_argument("dir"); sub.add_parser("check").add_argument("spec")
    for c in ("try", "gate", "judge", "disputes"):
        q = sub.add_parser(c); q.add_argument("spec"); q.add_argument("program")
        if c == "disputes": q.add_argument("--split", default="search", choices=SPLITS)
        if c == "judge": q.add_argument("--sealed", help="judge on this file of cases instead of the spec's")
    q = sub.add_parser("audit"); q.add_argument("spec"); q.add_argument("-n", type=int, default=40); q.add_argument("--split", default="sealed", choices=SPLITS); q.add_argument("--seed", type=int, default=0)
    q = sub.add_parser("build"); q.add_argument("spec"); q.add_argument("--agent", default="claude", help="claude, codex, or any command that reads the task on stdin and works in its current folder")
    q.add_argument("--out"); q.add_argument("--rounds", type=int, default=3); q.add_argument("--no-agent-sandbox", action="store_true", help="for an agent that brings its own sandbox")
    q = sub.add_parser("prepare"); q.add_argument("spec"); q.add_argument("--out")
    a = p.parse_args(argv)
    if a.cmd == "new": return new(a.dir)
    s = load_spec(a.spec)
    if a.cmd == "check": sys.exit(not check(s))
    if a.cmd == "prepare": out, _, _ = prepare(s, a.out or os.path.join("build", s["name"])); print(f"{out}/TASK.md is the task. When the agent is done: evalc gate, then evalc judge."); return
    if a.cmd == "try": return try_(s, a.program)
    if a.cmd == "gate": sys.exit(not gate(s, a.program)[1])
    if a.cmd == "judge":
        if a.sealed: s["cases"]["sealed"] = os.path.abspath(a.sealed)
        sys.exit(not judge(s, a.program))
    if a.cmd == "disputes": return disputes(s, a.program, a.split)
    if a.cmd == "audit": return audit(s, a.n, a.split, a.seed)
    sys.exit(not build(s, a.agent, a.out or os.path.join("build", s["name"]), a.rounds, not a.no_agent_sandbox))


if __name__ == "__main__": main()
