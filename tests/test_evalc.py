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

    def test_bound(self):
        self.assertAlmostEqual(evalc.at_most(0, 300), 1 - .05 ** (1 / 300), places=6); self.assertAlmostEqual(evalc.at_most(1, 100), 0.0466, places=3); self.assertEqual(evalc.at_most(5, 5), 1.0)

    def test_new_environment_loads(self):
        code, out = self.cli("new", f"{self.d}/mine"); self.assertEqual(code, 0, out); code, out = self.cli("check", f"{self.d}/mine/spec.json"); self.assertIn("1 sealed cases", out)


if __name__ == "__main__": unittest.main(warnings="ignore")
