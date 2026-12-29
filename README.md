# evalc

**Write the eval, get the program.**

evalc is a compiler. `javac` compiles Java, and `evalc` compiles an eval: a set of cases with their right answers, and how often a program must get them right. A coding agent writes the program. The build passes only if the program meets your targets on cases the agent never saw.

This repository has five programs built this way. The first decodes airport weather reports. This is its verdict on 285 reports from airports the agent never saw:

```
$ evalc judge environments/metar/spec.json programs/metar
sealed: 285 cases in 0.1 s
  right                 99.80%
  right_and_accepted    99.80%   target >= 97.00%   met
  wrong_but_accepted     0.00%   target <= 0.50%   met
  cases_done            98.95%
  cases_clean          100.00%
  0 of 1995 fields wrong but accepted, in 0 of 285 cases
  so the true rate is below 0.15% of fields if fields fail separately, and below 1.05% of cases (95%)
PASSED
```

The result is ordinary Python that you can read, run offline and keep. It calls no AI service when it runs.

## Install evalc and run it

You need Python 3.9 or later. evalc is one file with no dependencies. An environment that lists packages also needs [uv](https://docs.astral.sh/uv/), or the Python version it names.

```
git clone https://github.com/un-seen/evalc
cd evalc && pip install .
```

Score a program that is already here, then write one of your own:

```
evalc gate environments/metar/spec.json programs/metar
evalc build environments/metar/spec.json --agent claude
```

`evalc build` needs a coding agent on your computer. `claude` and `codex` have short names, and any command that reads a task on stdin works: `--agent "my-agent --flags"`.

## The source file is an eval

```json
{
  "about": "Decode a raw airport weather report (METAR) into the values the US National Weather Service publishes for it.",
  "fields": {
    "wind_knots":    {"type": "number"},
    "temperature_c": {"type": "number", "tolerance": 0.05}
  },
  "targets": {
    "right_and_accepted": [">=", 0.97],
    "wrong_but_accepted": ["<=", 0.005]
  },
  "cases": {"search": "search.jsonl", "gate": "gate.jsonl", "sealed": "sealed.jsonl"}
}
```

The cases are in three files. The agent works from `search.jsonl`. It never sees `gate.jsonl` or `sealed.jsonl`. Each line is one case: `{"id": "KJFK-1", "input": {...}, "answer": {"wind_knots": 12, "temperature_c": 3.9}}`.

The program must return a value for each field and say whether it accepts it: `{"value": 12, "accept": true}`. An accepted value is used with nobody checking it. A held value goes to a person. That is why there are two targets: a program that is unsure should say so, and one that is wrong and sure should fail.

## Rules hold for every output

Cases show what is right for some inputs. A rule says what must hold for all of them, and it needs no answers:

```json
"rules": ["dewpoint_c <= temperature_c", "gust_knots > wind_knots"]
```

A rule compares fields, and applies when every field in it has an accepted value. evalc uses rules in four places:

- **`check` tests the rule itself.** If a stored answer breaks it, the rule or the answer is wrong, and the build stops.
- **`gate` and `judge` fail a program on one break,** even when it meets its targets.
- **`rules` tests a program on inputs that have no answers.** The weather program kept its four rules on the latest report of all 5,150 airports.
- **`run` checks each output in use.** A value that breaks a rule is held for a person.

The first rule found a wrong answer in our sealed weather cases. The report has `03/32`, a typing error for 3.3 and 2.2 degrees, and the official decoder published a dew point of 32.

This borrows from TLA+, a language for writing down a system's design and checking rules in every state the design can reach. evalc does less: it tests a program on the inputs you give it, and proves nothing about the others.

## An input can be a photo or any other file

Name the file in the input: `{"photo": {"file": "photos/1.jpg"}}`. The program gets the path of a copy. A spec can also list packages with exact versions, such as a text reader with its model inside. evalc installs them once, and the program still runs with no network.

## A program can follow something over time

A case can be a sequence. It lists events, and the right state after each one:

```json
{"id": "flight-1", "events": [{"altitude_ft": 2450}, {"altitude_ft": null}], "states": [{"landings": 0}, {"landings": 1}]}
```

The program defines `step(state, event)` and returns the new state: the fields, and `memory` for anything else it wants to keep. evalc passes that state back with the next event. The program cannot see later events. All sequences take turns, one step each, so a program that keeps data anywhere else mixes them up.

Rules can compare a value with an earlier one:

```json
"rules": ["landings >= was.landings"]
```

`was.landings` is the last earlier value that the program accepted. `cases_clean` is a target for whole sequences: the share with no wrong accepted value.

## Every step has a reward

`evalc reward SPEC PROGRAM` prints a reward for each case, and for each step of a sequence. You can use it to train a model on the environment. The spec sets the amounts:

```json
"reward": {"right": 1, "held": 0, "wrong": -20, "broken_rule": -100}
```

A wrong accepted value costs far more than a held one, so guessing does not pay.

## How a build works

| Step | Cases used | What the agent learns |
|---|---|---|
| 1. `check` | sealed | Nothing. Three cheats run first, such as always giving the usual answer. If one passes, the build stops. |
| 2. The agent writes | search | Every case, every answer and every miss. |
| 3. `gate` | gate | Four totals. If a target is missed, the agent gets another round, three at most. |
| 4. `judge` | sealed | Nothing. The verdict is given once per program and written to a log. |

The program runs with no network, no file writes and no way to read the case files. It sees one input at a time.

## Five programs that passed

Each target was set before a program was written. Each row is the program's one verdict on the sealed cases.

| Program | What it does | Right and accepted | Wrong but accepted | Writing time |
|---|---|---|---|---|
| [`metar`](programs/metar/program.py) | Decodes airport weather reports into 7 values | **99.8%** (target 97%) | **0 of 1,995** (limit 0.5%) | 1.2 minutes |
| [`receipts`](programs/receipts/program.py) | Reads the subtotal, tax and total from a receipt's words and their positions | **91.5%** (target 80%) | **2 of 448**, 0.45% (limit 3%) | 3.4 minutes |
| [`receipt-photos`](programs/receipt-photos/program.py) | Reads the same three amounts from a photo of the receipt | **88.2%** (target 70%) | **3 of 448**, 0.67% (limit 3%) | 18 minutes |
| [`sms-spam`](programs/sms-spam/program.py) | Sorts text messages into spam and ham, meaning messages from people | **97.3%** (target 95%) | **6 of 1,529**, 0.39% (limit 1%) | 8.3 minutes |
| [`flights`](programs/flights/program.py) | Follows an airliner from its position reports: what it is doing, and how many times it has landed | **91.9%** (target 90%) | **58 of 30,215**, 0.19% (limit 1%) | 2.8 minutes |

A coding agent wrote each one in a folder made by `evalc prepare`. We read the log of its commands before running `gate` and `judge`. All five passed the gate in the first round.

**We also tested the first weather program on reports that did not exist when it was written.** It was finished at 10:18 UTC on 28 December 2026. On 43 reports issued from 10:20 to 11:00 that day, it got 300 of 301 values right and met both targets. The one miss was accepted: an airport sent a pressure of 1081 hPa, which is probably a typing error for 1018. The official decoder left it blank, and the program did not. This sample is small: the true rate of wrong accepted values could be as high as 1.57%. `make.py --after` in `environments/metar` draws a new set like this one.

**One command does all of it.** We then ran `evalc build environments/metar/spec.json --agent claude` once. It wrote a second weather program and passed it in 1.1 minutes: 99.8% right and accepted, and 0 of 1,995 wrong but accepted. The first program had already used those sealed cases, so this pass is weaker evidence than the one in the table.

**The programs differ in kind.** Two are rules and arithmetic. The photo program reads the text with RapidOCR, which is open source, and accepts an amount only when the receipt's own arithmetic supports it. The spam program is a small statistical model that the agent fitted itself, with its weights in a 172 KB file. To fit it again, copy `search.jsonl` into `programs/` and run `fit.py`.

**Reading from the photo cost little.** The words program gets a clean list of words and scores 91.5%. The photo program has to find the words itself and scores 88.2% on the same 151 receipts. A different agent wrote it, and it saw none of those receipts. Two of its three wrong accepted values are plain errors: it took "TOTAL" where the receipt also prints "GRAND TOTAL", and it read a damaged 54,000 as 5,000. The third is a receipt that prints the final amount only beside "CASH", which the answers do not count as a total.

**The flight program counts landings that nobody heard.** We removed reports from most flights, as if the receiver were far away. The 200 sealed flights have 112 landings, and in 54 of them no report came from the ground. The program accepted no wrong landing count. We also wrote a simple program to compare. It counts only the landings it hears and never holds a value, and it accepts something wrong in 80% of flights.

All 58 of its wrong accepted values are about climbing, descending or flying level. In 49 of them it said "level" and the aircraft was climbing or descending. The answer covers the minute after each report, which the program cannot see. In 75% of flights it accepted nothing wrong. The target was 70%, but 200 flights are too few to show that the true share is above 70%.

**The photo program did slightly worse on more photos.** After the first verdict we ran it on 366 other receipts from the same dataset that it had not been tested on. With the corrected answers it was right and accepted on 86.8%, and wrong but accepted on 9 of 1,082 (0.83%). With the answers as CORD stored them, those numbers were 85.7% and 20 of 1,088 (1.84%).

**We corrected the receipt answers after the first verdict.** CORD, the public dataset they come from, stored some amounts that its photos do not show. Reviewers who had not seen the stored answers read 412 of the 939 photos. We checked every difference against the photo again. We changed the answers of 23 receipts and stopped grading eight unclear amounts. [`corrections.jsonl`](environments/receipts/corrections.jsonl) lists each change with its reason.

**The corrected scores are not a fresh test.** 322 of those photos were picked because a program or a small model disagreed with the answer, or because the amounts looked inconsistent. That favours the programs, since an error they agree with is harder to find. The other 90 photos were picked at random, and none had a wrong answer.

**Some receipts were in the data twice.** CORD has some receipts as two photos, or as two orders of the same things. 27 of the 178 sealed receipts closely matched one in the search or gate set, so we took them out. The first verdicts, on all 178, were 91.5% and 89.1% right and accepted. They are still in each `evalc.log.jsonl`.

## Commands

| Command | What it does |
|---|---|
| `evalc new DIR` | Starts an environment: a spec and three case files |
| `evalc check SPEC` | Runs the cheats, and looks for inputs that are in two sets |
| `evalc build SPEC --agent claude` | Runs the four steps above |
| `evalc prepare SPEC` | Makes only the folder an agent works in, so you can run one yourself |
| `evalc try SPEC PROGRAM` | Scores on the search cases and shows every miss |
| `evalc gate SPEC PROGRAM` | Prints totals on the gate cases |
| `evalc judge SPEC PROGRAM` | Gives the verdict, and refuses to judge the same program twice |
| `evalc disputes SPEC PROGRAM` | Shows accepted misses beside their input, so you can see which side is wrong |
| `evalc rules SPEC PROGRAM INPUTS` | Checks the rules on inputs that have no answers |
| `evalc run SPEC PROGRAM INPUTS` | Runs the program, one JSON line out for each input |
| `evalc reward SPEC PROGRAM` | Prints the reward for each search case and step |
| `evalc audit SPEC` | Prints random answers to check by hand, and says what a clean sample would prove |

## Your answers are probably wrong somewhere

A right program is marked wrong when the stored answer is wrong. With a limit of 0.5%, a few bad answers are enough to fail a good program.

It happened here. The agent that wrote the receipts program reported a tax of 104,818 on a receipt that prints "10% 4,818". Our own script had joined the rate to the amount. We corrected the rule. It changed two search answers and two gate answers, and the sealed file came out identical, so the verdict stands.

Run `evalc audit` before the first build, and `evalc disputes` after it. Correct the answers, draw new sealed cases, then judge. If you correct answers after a verdict, the old verdict stands. Nothing is shown by a pass on cases that you edited to fit the program.

## What a pass does not show

- **It covers cases like the sealed ones.** A new form of input can still break the program.
- **Zero errors is not an error rate of zero.** evalc prints the highest true rate that your number of cases leaves plausible, by field and by case.
- **Sealed cases wear out.** Each program judged on them makes the next pass weaker evidence. evalc counts them and says so.
- **The sandbox is for mistakes, not for attackers.** It uses `sandbox-exec` on macOS and `bubblewrap` on Linux. Without either, evalc prints a warning and runs anyway. The agent itself keeps its network access, so a public dataset can be found online. Read `agent-1.log`.

## Add an environment

An environment is a spec, its cases and the script that made them. Public data only. [CONTRIBUTING.md](CONTRIBUTING.md) has the six checks we make before merging one.

## Data and licences

evalc is under the MIT licence. The cases keep their own licences:

- `metar`: reports from the [Aviation Weather Center](https://aviationweather.gov) of the US National Weather Service, in the public domain.
- `receipts`: [CORD v2](https://huggingface.co/datasets/naver-clova-ix/cord-v2) by Park et al., 2019, CC BY 4.0. We kept the words and their boxes, and removed the label on each word.
- `sms-spam`: [SMS Spam Collection](https://archive.ics.uci.edu/dataset/228/sms+spam+collection) by Almeida and Hidalgo, 2011, CC BY 4.0. We removed repeated messages.
- `receipt-photos`: the photos of the same CORD receipts, CC BY 4.0. They are not in this repository: `make.py` downloads 1.4 GB and makes smaller copies.
- `flights`: contains information from [adsb.lol](https://github.com/adsblol/globe_history_2026), made available under the [Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/). Our three case files are under the same licence. We kept one report every 90 seconds, removed some reports, and removed the aircraft and flight names.

Made by [hedwigai](https://www.hedwigai.com).
