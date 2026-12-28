import json, os, subprocess, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); sys.path.insert(0, ROOT)
import evalc

SPEC = {"name": "add", "about": "Add a and b.", "fields": {"sum": {"type": "number"}, "sign": {"type": "choice"}},
        "targets": {"right_and_accepted": [">=", .9], "wrong_but_accepted": ["<=", .01]}, "cases": {k: k + ".jsonl" for k in evalc.SPLITS}}
GOOD = "def run(x):\n    s = x['a'] + x['b']\n    return {'sum': {'value': s, 'accept': True}, 'sign': {'value': '-' if s < 0 else None, 'accept': True}}\n"


class Case(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.d = t.name; n = 0
        for k in evalc.SPLITS:
            with open(f"{self.d}/{k}.jsonl", "w") as f:
                for _ in range(40):
                    n += 1; a, b = n, -2 * n if n % 2 else 7; s = a + b
                    f.write(json.dumps({"id": f"c{n}", "input": {"a": a, "b": b}, "answer": {"sum": s, "sign": "-" if s < 0 else None}}) + "\n")
        self.spec(SPEC)

    def spec(self, s): json.dump(s, open(f"{self.d}/spec.json", "w"))

    def program(self, code, name="p"):
        os.makedirs(f"{self.d}/{name}", exist_ok=True); open(f"{self.d}/{name}/program.py", "w").write(code); return f"{self.d}/{name}"

    def cli(self, *a):
        r = subprocess.run([sys.executable, f"{ROOT}/evalc.py", *a], capture_output=True, text=True); return r.returncode, r.stdout + r.stderr

    def test_prepare_gives_nothing_away(self):
        code, out = self.cli("prepare", f"{self.d}/spec.json", "--out", f"{self.d}/out"); self.assertEqual(code, 0, out)
        self.assertEqual(sorted(os.listdir(f"{self.d}/out")), ["TASK.md", "evalc.py", "program", "search.jsonl", "spec.json", "try"])
        self.assertNotIn("sealed.jsonl", open(f"{self.d}/out/spec.json").read() + open(f"{self.d}/out/TASK.md").read())

    def judge(self, code, name="p"): return self.cli("judge", f"{self.d}/spec.json", self.program(code, name))

    def test_right_program_passes_once(self):
        code, out = self.judge(GOOD); self.assertEqual(code, 0, out); self.assertIn("PASSED", out)
        code, out = self.judge(GOOD); self.assertNotEqual(code, 0); self.assertIn("already judged", out)

    def test_wrong_accepted_fails_and_held_does_not_count_as_wrong(self):
        code, out = self.judge(GOOD.replace("x['b']", "x['b'] + (x['a'] % 10 == 0)")); self.assertEqual(code, 1, out)
        held = GOOD.replace("'accept': True}, 'sign'", "'accept': x['a'] % 10 != 0}, 'sign'").replace("x['b']", "x['b'] + (x['a'] % 10 == 0)", 1)
        code, out = self.judge(held, "q"); self.assertEqual(code, 0, out); self.assertIn("0 of 80 fields wrong but accepted", out)

    def test_inventing_a_value_the_input_lacks_is_wrong(self):
        code, out = self.judge(GOOD.replace("else None", "else '+'")); self.assertEqual(code, 1, out)

    def test_second_program_is_told_the_cases_are_used(self):
        self.judge(GOOD); code, out = self.judge(GOOD + "# two\n", "q"); self.assertIn("have judged 1 other program", out)

    def test_crash_and_slow_case_do_not_stop_the_rest(self):
        s = {**SPEC, "seconds_per_case": 1}; self.spec(s)
        code, out = self.judge("import os, time\n" + GOOD.replace("    s =", "    if x['a'] == 81: os._exit(3)\n    if x['a'] == 82: time.sleep(9)\n    if x['a'] == 83: 1/0\n    s =", 1))
        self.assertIn("3 cases stopped the program", out); self.assertIn("right                 92.50%", out)

    def test_program_cannot_read_the_answers_or_write_or_connect(self):
        if sys.platform != "darwin" and not evalc.shutil.which("bwrap"): self.skipTest("no sandbox here")
        probe = ("import socket\ndef can(f):\n    try: f(); return True\n    except Exception: return False\n"
                 f"R = [can(lambda: open({self.d + '/sealed.jsonl'!r}).read(1) or 1/0), can(lambda: open({self.d + '/x'!r}, 'w')), can(lambda: socket.create_connection(('1.1.1.1', 443), 2))]\n"
                 "def run(x): return {'sum': str(R), 'sign': None}\n")
        s = evalc.load_spec(f"{self.d}/spec.json"); c = evalc.load_cases(s, "search")[:1]
        self.assertEqual(evalc.execute(s, self.program(probe), c)[c[0]["id"]]["out"]["sum"], "[False, False, False]")

    def test_check_refuses_an_environment_a_cheat_passes(self):
        self.spec({**SPEC, "targets": {"right_and_accepted": [">=", 0]}}); code, out = self.cli("check", f"{self.d}/spec.json")
        self.assertEqual(code, 1); self.assertIn("rewards a cheat", out)

    def test_check_finds_an_input_in_two_sets(self):
        l = json.loads(open(f"{self.d}/search.jsonl").readline()); l["id"] = "again"; open(f"{self.d}/sealed.jsonl", "a").write(json.dumps(l) + "\n")
        code, out = self.cli("check", f"{self.d}/spec.json"); self.assertEqual(code, 1); self.assertIn("in more than one set", out)

    def test_build_with_any_command_as_the_agent(self):
        a = f"{self.d}/agent.py"; open(a, "w").write(f"import sys\nassert 'right_and_accepted >= 90.00%' in sys.stdin.read()\n"
            f"try: open({self.d + '/sealed.jsonl'!r}).read(1); print('LEAK')\nexcept OSError: print('hidden')\nopen('program/program.py', 'w').write({GOOD!r})\n")
        code, out = self.cli("build", f"{self.d}/spec.json", "--agent", f"{sys.executable} {a}", "--out", f"{self.d}/out"); self.assertEqual(code, 0, out)
        if sys.platform == "darwin" or evalc.shutil.which("bwrap"): self.assertIn("hidden", open(f"{self.d}/out/agent-1.log").read())
        r = subprocess.run([f"{self.d}/out/try"], capture_output=True, text=True); self.assertIn("target >= 90.00%   met", r.stdout, r.stderr)

    def test_build_stops_before_the_sealed_cases_when_the_gate_is_missed(self):
        a = f"{self.d}/agent.py"; open(a, "w").write("open('program/program.py', 'w').write('def run(x): return {}')\n")
        code, out = self.cli("build", f"{self.d}/spec.json", "--agent", f"{sys.executable} {a}", "--out", f"{self.d}/out", "--rounds", "2")
        self.assertEqual(code, 1); self.assertIn("sealed cases were not used", out); self.assertNotIn("judge", open(f"{self.d}/evalc.log.jsonl").read())

    def test_digest_ignores_python_cache_but_not_code(self):
        p = self.program(GOOD); d = evalc.digest(p); os.makedirs(p + "/__pycache__"); open(p + "/__pycache__/program.pyc", "w").write("x")
        self.assertEqual(evalc.digest(p), d); os.makedirs(p + "/lib"); open(p + "/lib/a.py", "w").write("x"); self.assertNotEqual(evalc.digest(p), d)

    def test_a_broken_rule_fails_a_program_that_meets_its_targets(self):
        self.spec({**SPEC, "rules": ["sum < 1000"]}); bad = GOOD.replace("s = x['a'] + x['b']", "s = x['a'] + x['b'] if x['a'] != 90 else 5000")
        code, out = self.cli("check", f"{self.d}/spec.json"); self.assertIn("kept by all", out)
        self.spec({**SPEC, "targets": {"right_and_accepted": [">=", .9]}, "rules": ["sum < 1000"]})
        code, out = self.judge(bad); self.assertEqual(code, 1, out); self.assertIn("BROKEN by accepted values in 1 of 40", out); self.assertNotIn("5000", out)
        code, out = self.judge(bad.replace("'value': s, 'accept': True", "'value': s, 'accept': s < 1000"), "q"); self.assertEqual(code, 0, out)

    def test_check_refuses_a_rule_the_answers_break(self):
        self.spec({**SPEC, "rules": ["sum > 0"]}); code, out = self.cli("check", f"{self.d}/spec.json"); self.assertEqual(code, 1); self.assertIn("so the rule or those answers are wrong", out)

    def test_a_rule_cannot_run_code(self):
        for r in ("__import__('os').getcwd() == sum", "sum.real > 0", "open(sum)", "[x for x in (1,)] == sum", "total > 1", "1 < 2"):
            self.spec({**SPEC, "rules": [r]}); code, out = self.cli("check", f"{self.d}/spec.json"); self.assertNotEqual(code, 0, r); self.assertNotIn("Traceback", out)

    def test_rules_and_run_need_no_answers(self):
        self.spec({**SPEC, "rules": ["sum < 10"]}); p = self.program(GOOD); f = f"{self.d}/in.jsonl"; open(f, "w").write('{"a": 1, "b": 2}\n{"id": "big", "input": {"a": 9, "b": 9}}\n')
        code, out = self.cli("rules", f"{self.d}/spec.json", p, f); self.assertEqual(code, 1); self.assertIn("in 1 of 2 cases", out)
        code, out = self.cli("run", f"{self.d}/spec.json", p, f); a, b = map(json.loads, out.splitlines())
        self.assertEqual((a["out"]["sum"]["accept"], b["out"]["sum"]["accept"], b["broken_rules"]), (True, False, ["sum < 10"])); self.assertEqual(b["id"], "big")

    def test_files_reach_the_program_as_copies_and_hidden_ones_stay_hidden(self):
        for k in evalc.SPLITS:
            os.makedirs(f"{self.d}/files/{k}"); rows = [json.loads(l) for l in open(f"{self.d}/{k}.jsonl")]
            for c in rows: open(f"{self.d}/files/{k}/{c['id']}.txt", "w").write(f"{c['input']['a']} {c['input']['b']}"); c["input"] = {"page": {"file": f"files/{k}/{c['id']}.txt"}}
            open(f"{self.d}/{k}.jsonl", "w").write("".join(json.dumps(c) + "\n" for c in rows))
        read = GOOD.replace("def run(x):\n", "def run(x):\n    assert x['page'].endswith('/input-page.txt')\n    a, b = map(int, open(x['page']).read().split()); x = {'a': a, 'b': b}\n")
        self.spec({**SPEC, "workers": 3}); code, out = self.judge(read); self.assertEqual(code, 0, out)
        code, out = self.cli("prepare", f"{self.d}/spec.json", "--out", f"{self.d}/out"); self.assertEqual(os.listdir(f"{self.d}/out/files"), ["search"])
        if sys.platform == "darwin" or evalc.shutil.which("bwrap"):
            spy = read.replace("    s =", f"    import glob\n    assert not [p for p in glob.glob({self.d + '/files/sealed/*'!r}) if open(p).read()]\n    s =", 1)
            s = evalc.load_spec(f"{self.d}/spec.json"); c = evalc.load_cases(s, "search")[:1]; r = evalc.execute(s, self.program(spy, "spy"), c)[c[0]["id"]]
            self.assertTrue("PermissionError" in r.get("error", "") or "out" in r, r)

    def test_packages_need_an_exact_version(self):
        self.spec({**SPEC, "packages": ["numpy"]}); code, out = self.cli("check", f"{self.d}/spec.json"); self.assertIn("exact version", out)

    def sequences(self, rules=("total >= was.total",)):
        """Add up the numbers seen so far. A null event says nothing."""
        n = 0
        for k in evalc.SPLITS:
            with open(f"{self.d}/{k}.jsonl", "w") as f:
                for _ in range(20):
                    n += 1; ev, st, t = [], [], 0
                    for j in range(5 + n % 3): x = None if j == 2 else n + j; t += x or 0; ev.append({"x": x}); st.append({"total": t})
                    f.write(json.dumps({"id": f"s{n}", "events": ev, "states": st}) + "\n")
        self.spec({**SPEC, "name": "sum", "fields": {"total": {"type": "number"}}, "rules": list(rules)})

    ADD = "def step(state, e):\n    t = (state['memory'] if state else 0) + (e['x'] or 0)\n    return {'total': {'value': t, 'accept': True}, 'memory': t}\n"

    def test_a_sequence_program_gets_its_state_back(self):
        self.sequences(); self.assertEqual(self.cli("check", f"{self.d}/spec.json")[0], 0)
        code, out = self.judge(self.ADD); self.assertEqual(code, 0, out); self.assertIn("in 0 of 20 cases", out); self.assertIn("reward 1.000", out)

    def test_state_kept_outside_the_state_is_mixed_up(self):
        self.sequences(rules=()); code, out = self.judge("T = 0\ndef step(state, e):\n    global T\n    T = (T if state else 0) + (e['x'] or 0)\n    return {'total': T}\n"); self.assertEqual(code, 1, out)

    def test_a_failed_step_leaves_the_state_and_the_rest_goes_on(self):
        self.sequences(); p = self.program(self.ADD.replace("    t =", "    if e['x'] is None: 1/0\n    t =", 1)); s = evalc.load_spec(f"{self.d}/spec.json"); c = evalc.load_cases(s, "search")
        rows = evalc.grade(s, c, evalc.execute(s, p, c)); self.assertEqual({r.case.split("#")[1] for r in rows if not r.right}, {"3"}); self.assertFalse(any(r.accepted and not r.right for r in rows))

    def test_was_is_the_last_accepted_value(self):
        s = {"rules": [evalc.Rule("a >= was.a", {"a": {"type": "number"}})], "fields": {"a": {"type": "number"}}}
        def broken(*v): return [i for i, _, _ in evalc.rule_breaks(s, {i: {"seq": "q", "out": {"a": {"value": x, "accept": ok}}} for i, (x, ok) in enumerate(v)})]
        self.assertEqual(broken((3, True), (1, False), (2, True), (3, True)), [2]); self.assertEqual(broken((3, False), (2, True)), [])
        with self.assertRaises(SystemExit): evalc.Rule("a >= was.b", {"a": {"type": "number"}})
        with self.assertRaises(SystemExit): evalc.Rule("a.real >= 0", {"a": {"type": "number"}})

    def test_reward_and_run_on_sequences(self):
        self.sequences(); p = self.program(self.ADD.replace("'value': t", "'value': t - 99 * (e['x'] is None)")); code, out = self.cli("reward", f"{self.d}/spec.json", p); self.assertEqual(code, 0, out)
        r = json.loads(out.splitlines()[0]); self.assertEqual(r["steps"][:4], [1, 1, -40, 1]); self.assertEqual(r["reward"], sum(r["steps"]))
        open(f"{self.d}/in.jsonl", "w").write(json.dumps({"id": "z", "events": [{"x": 5}, {"x": None}, {"x": 1}]}) + "\n")
        out = [json.loads(l) for l in self.cli("run", f"{self.d}/spec.json", p, f"{self.d}/in.jsonl")[1].splitlines()]
        self.assertEqual([(o["id"], o["out"]["total"]["accept"]) for o in out], [("z#1", True), ("z#2", False), ("z#3", True)]); self.assertEqual(out[1]["broken_rules"], ["total >= was.total"])

    def test_bound(self):
        self.assertAlmostEqual(evalc.at_most(0, 300), 1 - .05 ** (1 / 300), places=6); self.assertAlmostEqual(evalc.at_most(1, 100), 0.0466, places=3); self.assertEqual(evalc.at_most(5, 5), 1.0)

    def test_new_environment_loads(self):
        code, out = self.cli("new", f"{self.d}/mine"); self.assertEqual(code, 0, out); code, out = self.cli("check", f"{self.d}/mine/spec.json"); self.assertIn("1 sealed cases", out)


if __name__ == "__main__": unittest.main(warnings="ignore")
