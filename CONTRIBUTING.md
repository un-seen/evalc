# Add an environment

An environment is a folder in `environments/` with four things:

| File | What it holds |
|---|---|
| `spec.json` | The fields, the targets and the paths of the cases. Start with `evalc new environments/NAME`. |
| `make.py` | The script that builds the cases from their public source, with the source's link and licence at the top. |
| `search.jsonl`, `gate.jsonl`, `sealed.jsonl` | The cases, one JSON line each. |

We merge an environment when these hold:

1. **The data is public and its licence allows copies.** Private, customer or scraped personal data is not accepted.
2. **`evalc check` calls it sound.** Every cheat fails, and no input is in two sets.
3. **The sets are split by what will be new in use.** Different airports, later dates or other customers, rather than random rows of the same group, wherever the data allows it.
4. **The input does not give the answer away.** Remove labels, tags and an order of the data that come from the people who made the answers.
5. **Somebody read the answers.** Run `evalc audit` on at least 40, and write in the pull request how many were wrong.
6. **The targets were set before a program was written.** Say why they are the right ones for the task.

A program for an existing environment is welcome in `programs/`, with its line from `evalc.log.jsonl` and the agent that wrote it. State how many other programs the same sealed cases had already judged.

Run `python tests/test_evalc.py` before you open a pull request.
