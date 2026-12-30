# Leyline quick reference

One page: what to ask, and the command or tool behind it. The [README](../README.md) is the start;
[changes.md](changes.md), [understanding.md](understanding.md), [mcp-tools.md](mcp-tools.md) and
[indexing.md](indexing.md) have the detail.

## Set up once

```bash
pip install leyline-code                  # Python 3.10+; adds `leyline`
claude mcp add leyline -- leyline serve   # connect Claude Code (add -s user for every project)
leyline skills install                    # copy the skills into .claude/skills
```

Then ask your agent in plain words. It maps the code when it needs to. Every command also works by
hand, and each one ends with a `Next:` line. A name works wherever a command or tool takes an id
(`Engine.start`, `core.py`, `editor/core`), as long as it is one thing on the map.

Languages: C#, Python, TypeScript and JavaScript by default; `pip install 'leyline-code[languages]'`
adds Go, Rust, Java, Kotlin, Swift, C, C++, Ruby, PHP, Scala, Lua, Bash and GDScript.

## The main loop

| Step | Command | You read |
| --- | --- | --- |
| Map the code | `leyline map [repo ...]` (`--add` to grow a workspace) | A ten-line summary and `.leyline/map.html` |
| Plan a change | `<tests> \| leyline plan <id> --tests -` (`--compact`, `--page`) | `openspec/changes/<id>/leyline.md`: what will be written, what it affects, how you'll know it's done |
| Check it | `<tests> \| leyline check <id> --tests -` (`--compact`, `--page`) | The verdict, added to the same page. Exits 0 only when done as agreed |

`<tests>` is your test run, printing one pass or fail line per test: `pytest -rA`, JUnit XML (`--junitxml`), vitest or
`node --test` (TAP), `go test -v`, `jest --verbose`, `dotnet test --logger "console;verbosity=detailed"`, or
similar. Unchanged baseline runs are reused automatically across `plan` and `quick`. `<id>` is an OpenSpec change folder, `openspec/changes/<id>/`.

## By job

### Understand

| Job | Ask, for example | Skill | Command | MCP tool |
| --- | --- | --- | --- | --- |
| See one thing in detail | "What is `saveOne`, and what uses it?" | `leyline-ask` | `show <name>` (`search <word>` first when unsure of the name) | `search`, `expand`, `context` |
| Answer a question, citing code | "Who calls `saveOne`, and is that certain?" | `leyline-ask` | `show`, `impact`, `source` | `expand`, `impact`, `trace`, `source` |
| Explain a flow | "What happens when a user saves?" | `leyline-explain-flow` | `show "<words>"` or `find-flows "<words>"`, then `explain-path <start>` | `find_flows`, `explain_path`, `flow` |
| Get around a large module | "What's in `editor/host`?" | `leyline-explore-module` | `outline [module]`, `name-part` | `module_outline`, `name_part` |
| Onboard someone | "Write a tour of the payment code" | `leyline-tour` | `tour [id]` | `tours`, `tour`, `save_tour` |
| Context before editing | (the agent asks for this itself) | | `context <focus> --tokens N` | `context` |
| Find structural risk | "Which fields have no single owner?" | | `state`, `patterns`, `coupling [file]` | `shared_state`, `patterns`, `coupling` |
| Browse the map | | | `view`, `export -o map.html` | |

### Plan

| Job | Ask, for example | Skill | Command | MCP tool |
| --- | --- | --- | --- | --- |
| Assess a change's impact | "What would changing the validator's output affect?" | `leyline-change-impact` | `impact <name> [more ...]` | `propose_change`, `impact` (`extra_nodes`) |
| Design it as a spec | "Plan adding an export button, with tests" | `leyline-spec` | `plan <id>` | `plan` |
| Make a small change | "Make the retry count 3" | `leyline-quick-change` | `quick "<what>" --about NAME [--plan FILE]`, then `quick --done quick-<slug> [--mutants FILE]` | `quick` |
| Move a quick change up to a spec | (when the page says it has grown) | | `quick --to-spec <id> quick-<slug>` | none: the command only |
| Pick the tests to run | | | `affected-tests <id>` or `affected-tests --about <names>` | `affected_tests` (`names`) |

### Review

| Job | Ask, for example | Skill | Command | MCP tool |
| --- | --- | --- | --- | --- |
| Review a plan before code | "Stress-test the plan for loud-engine" | `leyline-adversarial-review` | `spec facts <id> --reviewer logic [--format md]` | `spec_review_facts` |
| One budgeted review packet | "Give me the leads and source bodies for pr-123" | `leyline-adversarial-review` | `audit [target] [--reviewer logic] [--tokens 4000]` | `audit_packet` |
| Review a PR (no spec) | "Review pull request 123" | `leyline-pr-review` | `pr main --about "<description>" [--mutants FILE] [--compact]` or `pr --github 123` (`HEAD` for dirty working tree) | `review_pr` |
| Re-review after new commits | "Review it again" | `leyline-pr-review` | `pr` again, with the same `--id` or `--github` | `review_pr` |
| Gate a merge in CI | | | `pr <base> --gate` (exits 1 while something blocks; set `[pr] blocking` in `openspec/leyline.toml`, incl. opt-in `hygiene`/`mutants`) | `review_pr` (`gate_passed`, `blocking`) |
| File a finding | (reviewers do this) | | `spec finding <id> --reviewer logic --severity high --claim "..." --evidence <node> --proposal "..."` | `spec_finding` |
| List findings | | | `spec findings <id>` | `spec_findings` |
| Decide a finding | "Reject f-7fdda7: it's on purpose" | | `spec resolve <finding> accepted\|rejected\|deferred "why"` | `spec_resolve` |

Only you resolve a finding. A rejection with a reason becomes a learning.

### Check

| Job | Command | MCP tool |
| --- | --- | --- |
| Was the spec done as agreed? | `check <id> --tests FILE [--coverage .coverage] [--mutants FILE]` | `check` |
| Plan mutation checks | `mutants [id\|quick-<slug>\|pr-<id>] [--only ...] [--files ...] [--since REF]` | `mutants` |
| Was the quick change done? | `quick --done quick-<slug> --tests FILE [--mutants FILE]` | `quick` |
| Restart from the code as it is now | `plan <id> --new-baseline` | `plan` |

### Over time

| Job | Command | MCP tool |
| --- | --- | --- |
| Past review decisions | `learnings`, `learnings retire <id> "why"` | `learnings` |
| Re-confirm a decision after its code changed | `learnings confirm <id>` | `learnings` (`confirm`) |
| Specs that no longer match the code | `drift [path]` (`--update`, `--no-refresh`, `--compact`, `--accept`) | `drift` |
| Architecture rules (runs in CI) | `rules`, `rules --confirm <id>` | `add_rule`, `check_rules` |
| Import measured coverage | `coverage <file>` | `coverage` |

## Verdicts

| Verdict | Task | Scenario | Blocks by default |
| --- | --- | --- | --- |
| proven | the code it names changed | its test passes, and failed or didn't exist before, or passed both times while running the changed code | |
| partial | some of the named code changed | some of its results pass, some fail | yes |
| contradicted | the named code didn't change, but other code did | its test fails | yes |
| inconclusive | the map can't place the code, or nothing changed | no result recorded | yes |
| needs a person | it names no code | it passes, but doesn't reach the changed code | no |
| unasserted | | it passes, but none of its own tests failed a mutant of the changed code it reaches (only with `--mutants`) | no |

A tick in `tasks.md` never counts. Change which verdicts block in `openspec/leyline.toml`:

```toml
[check]
blocking = ["contradicted", "inconclusive", "partial", "needs a person"]
```

`unasserted` is the one a project may add (`"unasserted"`) once it trusts its mutation results: a mutant that changes
nothing (an equivalent one) looks the same as a test that asserts nothing, so it does not block by default.

## Writing a spec Leyline can read

- Name code in backticks in `tasks.md`: `` `Engine.start` ``. A name that isn't on the map is new code.
- Start a task with add, remove or rename, or "change the signature", to have it read that way.
  Anything else is read as a change in behavior.
- Give each scenario the same name as the test that proves it.
- A scenario that says "for any", "always" or "never" is marked as one a property test fits.

## Where things live

| Path | What | In git? |
| --- | --- | --- |
| `.leyline/leyline.db` | The map | no (Leyline writes `.leyline/.gitignore`) |
| `.leyline/map.html` | The map page | no |
| `.leyline/snapshots/` | The code as it was when each change was planned | no |
| `.leyline/reviews/pr-<id>.md` | PR review pages | no |
| `openspec/changes/<id>/leyline.md` | The page for a change | yes |
| `openspec/leyline-learnings.json` | Past review decisions | yes |
| `openspec/leyline.toml` | Project settings (blocking verdicts) | yes |
