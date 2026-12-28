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
  evalc rules SPEC PROGRAM INPUTS     does the program keep the spec's rules on inputs that have no answers?
  evalc run SPEC PROGRAM INPUTS       use the program: one json line out per input, rule breakers held
  evalc reward SPEC PROGRAM           one json line per search case with its reward, for training a model on the environment

A spec names the fields, the targets and the cases. A case is one json line: {"id", "input", "answer"}.
A program is a folder with program.py, which defines run(input) and returns, for each field,
{"value": v, "accept": true or false}. Accept means the value may be used with nobody checking it.

A case can also be a sequence: {"id", "events": [...], "states": [...]}, with one state, the answer, for each event.
Its program defines step(state, event) and returns the new state: the same fields, and "memory" for anything else it
wants to keep. evalc hands that state back with the next event. The program sees no later event.
"""
import argparse, ast, collections, concurrent.futures, hashlib, itertools, json, os, random, shutil, subprocess, sys, tempfile, threading, time, types

VERSION = "0.3.0"
METRICS = ("right", "right_and_accepted", "wrong_but_accepted", "cases_done", "cases_clean")
REWARD = {"right": 1, "held": 0, "wrong": -20, "broken_rule": -20}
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
    s["hide"] = [os.path.join(base, os.path.expanduser(p)) for p in s.get("hide", [])]
    s["rules"] = [Rule(r, s["fields"]) for r in s.get("rules", [])]
    s["reward"] = {**REWARD, **s.get("reward", {})}
    if set(s["reward"]) != set(REWARD): sys.exit(f"a reward names {', '.join(REWARD)}")
    for p in s.get("packages", []):
        if "==" not in p: sys.exit(f"give the exact version of each package: {p}")
    return s


def read(p):
    with open(p, encoding="utf-8") as f: return f.read()


def write(p, text):
    with open(p, "w", encoding="utf-8") as f: f.write(text)


def load_cases(s, split):
    if split not in s["cases"]: sys.exit(f"the spec has no {split} cases")
    return read_cases(s["cases"][split])


def read_cases(path):
    """Each case remembers its folder, since a file named in an input is relative to it."""
    return [x for l in read(path).split("\n") if l.strip() for x in steps(json.loads(l), os.path.dirname(os.path.abspath(path)))]


def steps(c, folder):
    """A sequence becomes one case per event, named "id#1", "id#2"; "seq" says which sequence each belongs to."""
    if "events" not in c: return [{**c, "_dir": folder}]
    if "states" in c and len(c["states"]) != len(c["events"]): sys.exit(f"{c['id']} has {len(c['events'])} events and {len(c['states'])} states")
    return [{"id": f"{c['id']}#{i}", "seq": str(c["id"]), "input": e, "_dir": folder, **({"answer": c["states"][i - 1]} if "states" in c else {})} for i, e in enumerate(c["events"], 1)]


def whole(cases):
    """{case id: its steps}. A case that is not a sequence has one step."""
    out = {}
    for c in cases: out.setdefault(c.get("seq", c["id"]), []).append(c)
    return out


def files(c):
    """An input value of {"file": "photos/1.jpg"} is a file: the program is given the path of a copy."""
    return {k: os.path.join(c["_dir"], v["file"]) for k, v in c["input"].items() if isinstance(v, dict) and set(v) == {"file"}} if isinstance(c["input"], dict) else {}


# ---------------------------------------------------------------- rules: what must hold for every output, answer or no answer

class Rule:
    """A comparison over field names, such as "tax < total or tax == 0". It is checked when every field in it has an accepted value.
    In a sequence, was.total is the total at the last earlier step where every "was" field of the rule was accepted. So a rule must hold between any two steps."""
    ALLOWED = (ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.USub, ast.BinOp, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Compare,
               ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Eq, ast.NotEq, ast.In, ast.NotIn, ast.Tuple, ast.Constant, ast.Name, ast.Load, ast.Call, ast.Attribute)
    CALLS = {"abs": abs, "min": min, "max": max, "len": len}

    def __init__(self, text, fields):
        self.text = text
        try: tree = ast.parse(text, mode="eval")
        except SyntaxError: sys.exit(f"this rule is not a comparison: {text}")
        names, before, called = set(), set(), {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute):
                if not isinstance(n.value, ast.Name) or n.value.id != "was" or n.attr not in fields: sys.exit(f"the only dot a rule can use is was.FIELD: {text}")
                before.add(n.attr); called.add(id(n.value))
        for n in ast.walk(tree):
            if not isinstance(n, self.ALLOWED): sys.exit(f"a rule can only compare and add up fields: {text}")
            if isinstance(n, ast.Name) and id(n) not in called: names.add(n.id)
            if isinstance(n, ast.Call) and (not isinstance(n.func, ast.Name) or n.func.id not in self.CALLS): sys.exit(f"a rule can call {', '.join(self.CALLS)}: {text}")
        if not names or names - set(fields): sys.exit(f"this rule names no field, or one that the spec lacks: {text}")
        self.fields, self.before, self.numbers, self.code = names, before, {f for f in names | before if fields[f]["type"] == "number"}, compile(tree, "rule", "eval")

    def broken(self, values, was=None):
        """None when the rule does not apply, else whether these values break it."""
        if any(values.get(f) is None for f in self.fields) or any((was or {}).get(f) is None for f in self.before): return None
        plain = lambda v, names: {f: float(v[f]) if f in self.numbers else v[f] for f in names}
        try: return not eval(self.code, {"__builtins__": {}}, {**self.CALLS, **plain(values, self.fields), "was": types.SimpleNamespace(**plain(was or {}, self.before))})
        except (TypeError, ValueError, ZeroDivisionError): return True


def outputs(s, result):
    """{field: (value, accepted)} from whatever the program returned."""
    out = result.get("out") if isinstance((result or {}).get("out"), dict) else {}; o = {}
    for f in s["fields"]:
        if f in out: v = out[f]; o[f] = (v.get("value"), v.get("accept") is True) if isinstance(v, dict) else (v, True)
    return {f: (None if v == "" else v, a) for f, (v, a) in o.items()}


def rule_breaks(s, results):
    """[(case id, rule, values)] over the accepted values of every output. Values that break a rule never become its "was"."""
    bad, was = [], {}
    for i, r in results.items():
        v = {f: x for f, (x, ok) in outputs(s, r).items() if ok}
        for n, b in enumerate(s["rules"]):
            old = was.get((r.get("seq"), n))
            if b.broken(v, old): bad.append((i, b, {**{"was." + f: old[f] for f in sorted(b.before)}, **{f: v[f] for f in sorted(b.fields)}}))
            elif "seq" in r and b.before and all(v.get(f) is not None for f in b.before): was[r["seq"], n] = v
    return bad


def show_rules(s, results, detail=False):
    if not s["rules"]: return True
    bad = rule_breaks(s, results); n = len({i for i, _, _ in bad}); what = "steps" if any("seq" in r for r in results.values()) else "cases"
    print(f"  {len(s['rules'])} rules: " + (f"BROKEN by accepted values in {n} of {len(results)} {what}" if bad else f"kept in all {len(results)} {what}"))
    for i, b, v in bad[:20] if detail else []: print(f"  BREAKS A RULE  {i}  {b.text}: got {v}")
    return not bad

# ---------------------------------------------------------------- running a program

CHILD = """
import sys, json, os
out = os.fdopen(os.dup(1), 'w'); os.dup2(2, 1)
sys.path.insert(0, sys.argv[1]); os.chdir(sys.argv[1])
import program
out.write('ready\\n'); out.flush()
for line in sys.stdin:
    try: x = json.loads(line); r = {'out': program.step(x['state'], x['event']) if x['steps'] else program.run(x['input'])}
    except Exception as e: r = {'error': type(e).__name__ + ': ' + str(e)[:200]}
    out.write(json.dumps(r, default=str) + '\\n'); out.flush()
"""


def interpreter(s):
    """The Python that runs the program. A spec that names packages gets its own, made once and kept in ~/.cache/evalc."""
    if os.environ.get("EVALC_PYTHON"): return os.environ["EVALC_PYTHON"]
    if not s.get("packages"): return sys.executable
    want = json.dumps([s.get("python", "%d.%d" % sys.version_info[:2]), sorted(s["packages"])]); d = os.path.join(os.path.expanduser("~/.cache/evalc"), hashlib.sha256(want.encode()).hexdigest()[:16])
    py = os.path.join(d, "bin", "python")
    if not os.path.exists(os.path.join(d, "ready")):
        print("installing " + ", ".join(s["packages"]), file=sys.stderr); shutil.rmtree(d, ignore_errors=True)
        if shutil.which("uv"): steps = [["uv", "venv", "-q", "--python", json.loads(want)[0], d], ["uv", "pip", "install", "-q", "--python", py, *s["packages"]]]
        else: steps = [[shutil.which("python" + json.loads(want)[0]) or sys.exit(f"this environment needs uv, or Python {json.loads(want)[0]}"), "-m", "venv", d], [py, "-m", "pip", "install", "-q", *s["packages"]]]
        for c in steps: subprocess.run(c, check=True)
        write(os.path.join(d, "ready"), want)
    return py


def hidden(s, splits):
    """Every path that gives those splits away: the case files, the files they name, and what the spec hides."""
    out = [s["cases"][k] for k in splits if os.path.exists(s["cases"].get(k, ""))] + s["hide"]
    for k in splits:
        if k in s["cases"] and os.path.exists(s["cases"][k]): out += sorted({os.path.dirname(f) for c in load_cases(s, k) for f in files(c).values()})
    return [os.path.realpath(p) for p in out if os.path.exists(p)]


def mac_rules(paths): return "".join(f"(deny file-read* ({'subpath' if os.path.isdir(p) else 'literal'} {quoted(p)}))" for p in paths)
def linux_rules(paths): return [x for p in paths for x in (("--tmpfs", p) if os.path.isdir(p) else ("--ro-bind", "/dev/null", p))]


def quoted(p): return json.dumps(os.path.realpath(p))


def program_command(s, prog):
    """The program cannot reach the network, the case files, or write to the disk."""
    c = [interpreter(s), "-I", "-B", "-c", CHILD, prog]
    if os.environ.get("EVALC_NESTED"): return c        # already inside the agent's sandbox
    if sys.platform == "darwin":
        rules = "(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (literal \"/dev/null\"))"
        return ["sandbox-exec", "-p", rules + mac_rules(hidden(s, s["cases"]))] + c
    if shutil.which("bwrap"):
        return ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", *linux_rules(hidden(s, s["cases"])), "--unshare-net", "--die-with-parent"] + c
    print("warning: no sandbox found (install bubblewrap); the program could read the answers", file=sys.stderr)
    return c


class Runner:
    def __init__(self, cmd): self.cmd, self.p, self.tmp = cmd, None, tempfile.TemporaryDirectory()

    def start(self):
        self.err = tempfile.TemporaryFile("w+")
        self.p = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err, text=True,
                                  env={"PATH": "/usr/bin:/bin", "PYTHONHASHSEED": "0"})
        if self.p.stdout.readline() != "ready\n":
            self.err.seek(0); sys.exit("the program does not load:\n" + self.err.read()[-2000:])

    def ask(self, c, seconds, state=None):
        if self.p is None: self.start()
        x = c["input"]
        for k, path in files(c).items():     # a copy with a plain name, so that the path says nothing about the case
            to = os.path.join(os.path.realpath(self.tmp.name), "input-" + k + os.path.splitext(path)[1].lower()); shutil.copy(path, to); x = {**x, k: to}
        t = threading.Timer(seconds, self.p.kill); t.start()
        try:
            self.p.stdin.write(json.dumps({"steps": True, "state": state, "event": x} if "seq" in c else {"steps": False, "input": x}) + "\n"); self.p.stdin.flush(); line = self.p.stdout.readline()
        except BrokenPipeError: line = ""
        t.cancel()
        if line: return json.loads(line)
        self.p.wait(); self.p = None
        return {"error": f"stopped, or took over {seconds} s"}

    def close(self):
        if self.p: self.p.stdin.close(); self.p.wait()
        self.tmp.cleanup()


def execute(s, prog, cases):
    """One input at a time: a program never sees two cases at once. A spec can ask for several copies of it side by side.
    Sequences take turns, one step each, so a program that keeps something outside its state mixes them up. A step that fails leaves the state as it was."""
    seqs = list(whole(cases).values()); limit, n = s.get("seconds_per_case", 10), max(1, min(s.get("workers", 1), len(seqs))); cmd = program_command(s, os.path.realpath(prog))
    def part(k):
        r, state, out = Runner(cmd), {}, []
        try:
            for turn in itertools.zip_longest(*seqs[k::n]):
                for c in turn:
                    if c is None: continue
                    a = r.ask(c, limit, state.get(c.get("seq")))
                    if "seq" in c:
                        a["seq"] = c["seq"]
                        if isinstance(a.get("out"), dict): state[c["seq"]] = a["out"]
                    out.append((c["id"], a))
            return out
        finally: r.close()
    if n == 1: done = dict(part(0))
    else:
        with concurrent.futures.ThreadPoolExecutor(n) as pool: done = dict(x for p in pool.map(part, range(n)) for x in p)
    return {c["id"]: done[c["id"]] for c in cases}


# ---------------------------------------------------------------- grading

Row = collections.namedtuple("Row", "case field value accepted right want seq")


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
        out = outputs(s, results.get(c["id"]) or {})
        for name, f in s["fields"].items():
            if name not in c["answer"]: continue
            v, ok = out.get(name, (None, False)); want = c["answer"][name]
            rows.append(Row(c["id"], name, v, ok, name in out and same(f, v, want), want, c.get("seq", c["id"])))
    return rows


def metrics(rows):
    n = len(rows) or 1; by = collections.defaultdict(list)
    for r in rows: by[r.seq].append(r)
    return {"right": sum(r.right for r in rows) / n,
            "right_and_accepted": sum(r.right and r.accepted for r in rows) / n,
            "wrong_but_accepted": sum(r.accepted and not r.right for r in rows) / n,
            "cases_done": sum(all(r.right and r.accepted for r in v) for v in by.values()) / (len(by) or 1),
            "cases_clean": sum(not any(r.accepted and not r.right for r in v) for v in by.values()) / (len(by) or 1)}


def rewards(s, rows, results):
    """{step or case id: reward}: something for each right value, nothing for one held, and a loss for each wrong accepted value and each broken rule."""
    w = s["reward"]; out = dict.fromkeys(results, 0)
    for r in rows: out[r.case] += w["held"] if not r.accepted else w["right"] if r.right else w["wrong"]
    for i, _, _ in rule_breaks(s, results): out[i] += w["broken_rule"]
    return out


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
    last = list(whole(S).values())[-1]
    for steps_ in whole(cases).values():      # for a sequence: the states of another sequence, step for step
        for i, c in enumerate(steps_): out["repeats the last answer"][c["id"]] = {"out": last[min(i, len(last) - 1)]["answer"]}
        last = steps_
    return {n: metrics(grade(s, cases, r)) for n, r in out.items()}


# ---------------------------------------------------------------- printing

def show(s, rows):
    m = metrics(rows); ok = meets(s, m)
    for k in METRICS:
        t = s["targets"].get(k)
        print(f"  {k:20} {m[k]:7.2%}" + (f"   target {t[0]} {t[1]:.2%}   {'met' if ok[k] else 'MISSED'}" if t else ""))
    k, n = sum(r.accepted and not r.right for r in rows), len(rows)
    bad, cs = len({r.seq for r in rows if r.accepted and not r.right}), len({r.seq for r in rows})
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


def file_digest(p):
    h = hashlib.sha256(bytes_of(p))
    for c in read_cases(p):
        for f in files(c).values(): h.update(bytes_of(f))
    return h.hexdigest()[:16]

def log_path(s): return os.path.join(s["_dir"], "evalc.log.jsonl")
def read_log(s): return [json.loads(l) for l in read(log_path(s)).splitlines()] if os.path.exists(log_path(s)) else []
def write_log(s, **rec):
    with open(log_path(s), "a") as f: f.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **rec}) + "\n")


# ---------------------------------------------------------------- commands

def earlier(q, rule):
    """[(step, an earlier answer)] to check a rule on: the last one before it, and one from any time before."""
    out, past, pick = [], [], random.Random(q[0]["id"])
    for c in q:
        out += [(c, w) for w in ([past[-1], pick.choice(past)] if past else [None])]
        if rule.before and all(c["answer"].get(f) is not None for f in rule.before): past.append(c["answer"])
    return out


def check(s):
    ok = True; sets = {k: load_cases(s, k) for k in s["cases"]}; cs = sets["sealed"]
    n = {k: len(whole(v)) for k, v in sets.items()}
    print(f"{s['name']}: " + ", ".join(f"{n[k]} {k}" for k in sets) + " cases" + (f", {sum(map(len, sets.values()))} steps in all" if any("seq" in c for c in cs) else ""))
    for n, m in cheats(s, cs).items():
        passed = all(meets(s, m).values()); ok &= not passed
        print(f"  {n:26} right {m['right']:6.1%}   {'PASSES: the environment rewards a cheat' if passed else 'fails, as it should'}")
    ids, seen = collections.Counter(c["id"] for v in sets.values() for c in v), {}
    twice = [i for i, n in ids.items() if n > 1]
    for k, v in sets.items():
        for w in whole(v).values(): seen.setdefault(json.dumps([{**c["input"], **{f: hashlib.sha256(bytes_of(p)).hexdigest() for f, p in files(c).items()}} if files(c) else c["input"] for c in w], sort_keys=True), set()).add(k)
    shared = sum(len(v) > 1 for v in seen.values())
    if twice: ok = False; print(f"  {len(twice)} ids are used twice")
    if shared: ok = False; print(f"  {shared} inputs are in more than one set, so a program could remember them")
    if not twice and not shared: print("  no case is in two sets")
    wrong = s.get("wrong_answers", {})     # {case id: why}: still graded as stored, so that past verdicts stay comparable
    if wrong: print(f"  {len(wrong)} answers known to be wrong are left out of the rule check")
    for r in s["rules"]:
        used = [(k, c, r.broken(c["answer"], w)) for k, v in sets.items() for q in whole(v).values() for c, w in earlier(q, r) if c["id"] not in wrong and c.get("seq") not in wrong]; used = [(k, c, b) for k, c, b in used if b is not None]; bad = [(k, c) for k, c, b in used if b]
        print(f"  rule: {r.text}   " + (f"BROKEN by {len(bad)} of {len(used)} answers, so the rule or those answers are wrong" if bad else f"kept by all {len(used)} answers it applies to"))
        for k, c in [x for x in bad if x[0] == "search"][:3]: print(f"    {c['id']}: { {f: c['answer'][f] for f in sorted(r.fields)} }")
        ok &= not bad
    n = sum(f in c["answer"] for c in cs for f in s["fields"]); t = s["targets"].get("wrong_but_accepted")
    print(f"  {n} sealed fields: a program with no errors would show a true rate below {at_most(0, n):.2%}")
    if t and at_most(0, n) > t[1]: print(f"  too few sealed fields to show {t[1]:.2%}: a pass will be weaker than the target reads")
    for f in s["fields"]:
        v = collections.Counter(json.dumps(c["answer"][f]) for c in cs if f in c["answer"])
        if v and v.most_common(1)[0][1] / sum(v.values()) > .95: print(f"  {f}: one answer covers {v.most_common(1)[0][1] / sum(v.values()):.0%} of cases, so it measures little")
    if not any(r["cmd"] == "audit" for r in read_log(s)): print("  nobody has checked the answers yet: run evalc audit")
    print("  sound" if ok else "  NOT SOUND"); return ok


def score(s, prog, split):
    cs = load_cases(s, split); t = time.time(); res = execute(s, prog, cs); rows = grade(s, cs, res)
    n = len(whole(cs)); print(f"{split}: {n} cases{f', {len(cs)} steps,' if len(cs) > n else ''} in {time.time() - t:.1f} s"); crashes(res)
    print(f"  reward {sum(rewards(s, rows, res).values()) / (len(rows) or 1):.3f} a field, where {s['reward']['right']} is perfect")
    return cs, rows, show_rules(s, res, detail=split == "search")


def try_(s, prog, limit=200):
    cs, rows, _ = score(s, prog, "search"); show(s, rows); by_field(s, rows)
    miss = [r for r in rows if not (r.right and r.accepted)]; miss.sort(key=lambda r: not (r.accepted and not r.right))
    for r in miss[:limit]: print(f"  {'WRONG, ACCEPTED' if r.accepted and not r.right else 'held, wrong' if not r.right else 'held, right'}  {r.case}  {r.field}: got {r.value!r}, want {r.want!r}")
    if len(miss) > limit: print(f"  and {len(miss) - limit} more")


def gate(s, prog):
    cs, rows, kept = score(s, prog, "gate"); m, ok = show(s, rows); ok = ok and kept
    write_log(s, cmd="gate", program=digest(prog), metrics=m, rules_kept=kept, passed=ok); return {**m, "rules_kept": kept}, ok


def judge(s, prog):
    d, key = digest(prog), file_digest(s["cases"]["sealed"]); past = [r for r in read_log(s) if r["cmd"] == "judge" and r["sealed"] == key]
    if any(r["program"] == d for r in past): sys.exit("this program was already judged on these cases; the first verdict stands")
    if past: print(f"note: these sealed cases have judged {len(past)} other program(s), so a pass is weaker evidence. Draw new ones when you can.")
    cs, rows, kept = score(s, prog, "sealed"); m, ok = show(s, rows); ok = ok and kept; by_field(s, rows)
    for n, c in cheats(s, cs).items():
        if all(meets(s, c).values()): ok = False; print(f"  a cheat also passes: {n}")
    if s.get("previous"):
        old = {(r.case, r.field): r.right and r.accepted for r in grade(s, cs, execute(s, os.path.join(s["_dir"], s["previous"]), cs))}
        broke = sum(old[r.case, r.field] and r.accepted and not r.right for r in rows); lim = s.get("max_new_breaks", 0.005)
        print(f"  {broke} fields the previous program got right are now wrong but accepted ({broke / len(rows):.2%}, limit {lim:.2%})"); ok &= broke / len(rows) <= lim
    write_log(s, cmd="judge", program=d, sealed=key, metrics=m, rules_kept=kept, passed=bool(ok))
    print("PASSED" if ok else "FAILED"); return ok


def disputes(s, prog, split="search"):
    cs, rows, _ = score(s, prog, split); by = {c["id"]: c for c in cs}; bad = [r for r in rows if r.accepted and not r.right]
    print(f"{len(bad)} accepted misses. For each, read the input and decide: is the program wrong, or the answer?")
    for r in bad: print(f"\n{r.case}  {r.field}\n  program: {r.value!r}\n  answer:  {r.want!r}\n  input:   {json.dumps(by[r.case]['input'], ensure_ascii=False)[:1500]}")
    if split == "sealed": print("\nCorrect answers for the next version of the cases. The verdict you already have stands.")
    write_log(s, cmd="disputes", split=split, program=digest(prog), accepted_misses=len(bad))


def audit(s, n, split="sealed", seed=0):
    cs = [(c, f) for c in load_cases(s, split) for f in s["fields"] if f in c["answer"]]; pick = random.Random(seed).sample(cs, min(n, len(cs)))
    for c, f in pick: print(f"\n{c['id']}  {f}: {c['answer'][f]!r}\n  {json.dumps(c['input'], ensure_ascii=False)[:1500]}")
    print(f"\nIf all {len(pick)} are right, fewer than {at_most(0, len(pick)):.1%} of answers are wrong (95%). If one is wrong, fewer than {at_most(1, len(pick)):.1%}.")
    write_log(s, cmd="audit", split=split, shown=len(pick), seed=seed)


def read_inputs(path):
    """A line is a bare input, {"id", "input"} or {"id", "events"}. Answers are not needed and not looked at."""
    out = []
    for n, l in enumerate(sys.stdin if path == "-" else read(path).split("\n"), 1):
        if not l.strip(): continue
        x = json.loads(l); known = isinstance(x, dict) and ("input" in x or "events" in x)
        out += steps({"id": str(x.get("id", n)), **{k: x[k] for k in ("input", "events") if k in x}} if known else {"id": str(n), "input": x}, os.path.dirname(os.path.abspath(path)))
    return out


def rules(s, prog, path):
    if not s["rules"]: sys.exit("the spec has no rules")
    cs = read_inputs(path); t = time.time(); res = execute(s, prog, cs); o = [outputs(s, r) for r in res.values()]
    print(f"{len(cs)} inputs without answers in {time.time() - t:.1f} s"); crashes(res)
    n = len(cs) * len(s["fields"]) or 1; print(f"  {sum(ok for x in o for _, ok in x.values()) / n:.2%} of fields accepted")
    bad = {i for i, _, _ in rule_breaks(s, res)}; ok = show_rules(s, res, detail=True)
    print(f"  so accepted values break a rule in fewer than {at_most(len(bad), len(cs)):.2%} of inputs like these (95%). A value can keep every rule and still be wrong.")
    write_log(s, cmd="rules", program=digest(prog), inputs=len(cs), broken=len(bad)); return ok


def run(s, prog, path):
    """The rules are also checked in use: a value that breaks one goes to a person."""
    cs = read_inputs(path)
    res = execute(s, prog, cs); broken = collections.defaultdict(list)
    for i, b, _ in rule_breaks(s, res): broken[i].append(b)
    for i, r in res.items():
        o = outputs(s, r); bad = broken[i]; held = {f for b in bad for f in b.fields}
        rec = {"id": i, "out": {f: {"value": o.get(f, (None, False))[0], "accept": o.get(f, (None, False))[1] and f not in held} for f in s["fields"]}}
        if bad: rec["broken_rules"] = [b.text for b in bad]
        if "error" in r: rec["error"] = r["error"]
        print(json.dumps(rec, ensure_ascii=False))


def reward(s, prog, split="search"):
    cs = load_cases(s, split); res = execute(s, prog, cs); w = rewards(s, grade(s, cs, res), res)
    for i, q in whole(cs).items(): print(json.dumps({"id": i, "reward": sum(w[c["id"]] for c in q), **({"steps": [w[c["id"]] for c in q]} if "seq" in q[0] else {})}))


TASK = """You are the code-writing step of a compiler. Write program/program.py so that it meets every target on cases you have not seen.

program.py defines {signature} and returns, for each field, {{"value": v, "accept": true or false}}. A value of None says the input has no such value.
Accept true means the value is used with nobody checking it; false sends it to a person. A wrong accepted value is the costly error.
It runs with {library}, one input at a time, with no network and no file writes. {seconds} seconds an input at most.

Task: {about}
Fields: {fields}
Targets, over all graded fields: {targets}
{more}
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
    no = hidden(s, [k for k in s["cases"] if k != "search"])
    if sys.platform == "darwin":
        return ["sandbox-exec", "-p", "(version 1)(allow default)" + mac_rules(no), "/bin/sh", "-c", cmd]
    if shutil.which("bwrap"):
        return ["bwrap", "--dev-bind", "/", "/", *linux_rules(no), "/bin/sh", "-c", cmd]
    print("warning: no sandbox found (install bubblewrap); nothing stops the agent from reading the hidden cases", file=sys.stderr)
    return ["/bin/sh", "-c", cmd]


def prepare(s, out, feedback=""):
    """The folder an agent works in: the task, the search cases and a way to score. Nothing about the other cases."""
    out = os.path.abspath(out); prog = os.path.join(out, "program"); os.makedirs(prog, exist_ok=True)
    shutil.copy(s["cases"]["search"], os.path.join(out, "search.jsonl")); shutil.copy(os.path.abspath(__file__), os.path.join(out, "evalc.py"))
    for c in load_cases(s, "search"):
        for k, f in files(c).items(): to = os.path.join(out, c["input"][k]["file"]); os.makedirs(os.path.dirname(to), exist_ok=True); shutil.copy(f, to)
    pub = {k: v for k, v in s.items() if k in ("name", "about", "fields", "targets", "seconds_per_case", "packages", "python", "workers", "reward")}; pub["rules"] = [r.text for r in s["rules"]]
    py = interpreter(s); more = "".join(f"Rule, for accepted values: {r.text}. One break fails the build.\n" for r in s["rules"])
    if any(files(c) for c in load_cases(s, "search")): more += "An input written as {\"file\": ...} reaches run() as the full path of that file, so open it from there.\n"
    seq = any("seq" in c for c in load_cases(s, "search"))
    if seq: more += ("A case is a sequence: a list of events, and the right state after each one. step gets the state it returned for the event before (None at the first event) and the next event.\n"
                     "Keep anything else you need under \"memory\" in the state: it must be plain json. Sequences take turns, so anything kept outside the state gets mixed up. Later events are not visible.\n"
                     "In a rule, was.x is the last earlier accepted value. cases_clean is the share of whole sequences with no wrong accepted value.\n")
    if s.get("packages"): more += f"Use {py} for your own experiments: it has the packages.\n"
    write(os.path.join(out, "spec.json"), json.dumps({**pub, "cases": {"search": "search.jsonl"}}, indent=1))
    t = os.path.join(out, "try"); write(t, f'#!/bin/sh\ncd "$(dirname "$0")" && EVALC_NESTED=1 EVALC_PYTHON="{py}" "{sys.executable}" evalc.py try spec.json program\n'); os.chmod(t, 0o755)
    task = TASK.format(seconds=s.get("seconds_per_case", 10), about=s.get("about", s["name"]), fields=json.dumps(s["fields"]), signature="step(state, event)" if seq else "run(input)", n=len(whole(load_cases(s, "search"))), feedback=feedback, more=more,
                       library="the Python standard library and " + ", ".join(s["packages"]) if s.get("packages") else "the Python standard library only",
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
        feedback = "\nThis is another round. program/program.py is your last version. On hidden cases it scored: " + "; ".join(f"{k} {v:.2%}" for k, v in m.items() if k in METRICS) + ("" if m["rules_kept"] else "; accepted values broke a rule") + ". The targets are not all met. Make it generalise better."
    if not passed: print("\nFAILED: the hidden targets were not met, so the sealed cases were not used"); return False
    print(); return judge(s, prog)


NEW = {"name": "", "about": "Say in one or two sentences what goes in and what comes out.",
       "fields": {"total": {"type": "number", "tolerance": 0.005}, "currency": {"type": "choice"}},
       "targets": {"right_and_accepted": [">=", 0.9], "wrong_but_accepted": ["<=", 0.01]},
       "rules": ["total >= 0"], "cases": {k: f"{k}.jsonl" for k in SPLITS}}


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
    for c in ("rules", "run"): q = sub.add_parser(c); q.add_argument("spec"); q.add_argument("program"); q.add_argument("inputs", help="a file of json lines, or - for stdin")
    q = sub.add_parser("reward"); q.add_argument("spec"); q.add_argument("program"); q.add_argument("--split", default="search", choices=SPLITS)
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
    if a.cmd == "rules": sys.exit(not rules(s, a.program, a.inputs))
    if a.cmd == "run": return run(s, a.program, a.inputs)
    if a.cmd == "reward": return reward(s, a.program, a.split)
    if a.cmd == "audit": return audit(s, a.n, a.split, a.seed)
    sys.exit(not build(s, a.agent, a.out or os.path.join("build", s["name"]), a.rounds, not a.no_agent_sandbox))


if __name__ == "__main__": main()
