# Task 30: `gitmotive search`
Status: done
Type: feat
Scope: cli
Depends on: none
## Goal
Add `gitmotive search` exactly as described in `.hq/spec.md`, section "Amendment: `gitmotive search`". This lets a user ask "where did we discuss X?" and land on the `file:line`s that still carry that intent.

## Changes
1. **`gitmotive/resolve.py`.** Add a whole-file ownership helper, for example `owned_lines(root, file, events) -> dict[prompt_id, list[int]]`:
   - It runs `git blame --porcelain` **once** for the file and reads the working-tree text once.
   - It assigns each line to the prompt of its top match, using the **same scoring as `find`**: same commit +100, line text in edit +50, uncommitted +10, then newest ts.
   - Refactor `find` so both share one scoring function. `find`'s output must not change: the existing tests must pass unchanged.
2. **`gitmotive/cli.py`**
   - Add `cmd_search`, plus a `USAGE` entry placed after `log`: `gitmotive search <term>... [--file PATH] [--limit N] [--all]`, described as "find prompts/reasoning by text; shows file:line ranges that still carry them".
   - Collapse line numbers into ranges.
   - Follow the exit codes in the spec.
   - Handle `-h`/`--help` through the existing mechanism.
   - Make sure `help search` works.
3. **Docs.**
   - README: add `search` to the command table, the quickstart list and the short example near the top, where it fits.
   - `scripts/docs_src/quickstart.md`: add a `gitmotive search` example.
   - Regenerate the docs with `python3 scripts/gen_docs.py`.
   - Make sure `test_public_text`/`test_docs_sync` pass. The site's docs page is generated from `USAGE`.
4. **Tests.** Add `tests/test_search.py`, using a temp git repo and store like the existing e2e/stamp tests. Cover:
   - AND matching across a prompt and reasoning, case-insensitively
   - newest first, and `--limit` / `--all`
   - `--file` filtering
   - ranges that collapse correctly
   - **consistency:** for every listed line, `resolve.find(...)[2][0].edit.prompt_id` is the result's prompt
   - a line overwritten by a later prompt moves to that prompt
   - `(no lines survive)`, `(file removed)` and `(no edits)`
   - exit codes 0, 1 and 2
   - exactly one blame call per file (patch or count the subprocess calls)
   - the help entry
5. **Don't touch** capture, the adapters or the site viewer. `site/demo/data.json` stays as it is.

Edit files with the Edit/Write tools only. Don't commit.

## Acceptance criteria
- [ ] Behaves exactly as the spec amendment says
- [ ] The existing `why`/`log` output is unchanged. Old tests stay untouched except for two registry updates (manager decision on the round 1 spec issue): `tests/test_cli_meta.py:78` lists `search` after `log`, and `tests/test_public_text.py:31` adds `"search"` to `REAL_COMMANDS`
- [ ] `python3 scripts/gen_docs.py --check` passes
- [ ] The full test command passes: `export GITMOTIVE_AUDIT_DENYLIST=.hq/audit-denylist; for f in tests/test_*.py; do python3 "$f" || exit 1; done`
- [ ] `python3 scripts/audit_public.py --tree --denylist .hq/audit-denylist` exits 0
- [ ] Manual check on this repo's real store: `PYTHONPATH=. python3 -m gitmotive search cloudflare` prints sensible results. Paste a short excerpt into the notes.
## Tests
tests/test_search.py as in item 4, plus the full suite.
## Spec issue
The task can't be done as written. Acceptance says "all old tests pass untouched". But the required `USAGE` entry and docs changes make two existing tests fail, and those tests hard-code the current command set:

1. `tests/test_cli_meta.py:78` (`test_usage_keys_and_doc`) asserts `list(cli.USAGE) == ["why", "log", "stamp", "install", "capture", "help"]`. Adding `"search"` to `USAGE` after `log` (item 2) fails this assertion.
2. `tests/test_public_text.py:31`: `REAL_COMMANDS = {"why", "log", "stamp", "install", "capture", "help", "--version", "-V"}`. The command check fails on any `gitmotive search` inside code in README.md or site/**. That includes the README additions (item 3) and the generated `site/docs/index.html`, whose CLI reference shows `USAGE` usage lines inside `<pre>`.

Nothing has been implemented yet. No source, test or docs files were changed.

**Proposed fix:** amend the acceptance criterion so these two exact edits are allowed, while every other old test stays untouched:
- `test_cli_meta.py:78` becomes `["why", "log", "search", "stamp", "install", "capture", "help"]`
- `test_public_text.py:31`: add `"search"` to `REAL_COMMANDS`

Both are registry updates that come with adding a command, and neither weakens a check. The intent ("existing `why`/`log` output unchanged; `find`'s output unchanged") is unaffected.

**Manager decision (round 1):** accepted as proposed. Allow exactly those two edits.

### Spec issue 2 (round 1 retry): one blame per file cannot always agree with `why`
Two "must" rules in the amendment conflict:
- **Cost:** at most one `git blame` per file per search.
- **Consistency:** `git motive file:N` must name the same prompt for every listed line.

`why` (through `resolve.find` → `blame_line`) runs `git blame -p -w -C -C -L N,N`. With `-C -C`, git detects copies by chunk, so a whole-file blame can attribute a line to a different commit or original file than a one-line `-L` blame does. Example on this repo:
- `git blame -p -w -C -C -L 4,4 -- .github/workflows/site-checks.yml` gives `4696c57…`
- the whole-file blame gives line 4 to `1e62655…`

A single call with many `-L n,n` ranges doesn't help: git merges them and gives the whole-file answer (checked). Measured on this repo's real store, across all 71 existing files the store's edits touch:
- 8539 lines owned under whole-file blame
- **90 (~1%)** where `find(...)[2][0]` names a different prompt (in site-checks.yml, export_demo.py, test_viewer.py and others)

No implementation can satisfy both rules for every line.

State of the work: `resolve.py` is done (`_rank` is the shared scoring, `blame_file`, `file_lines`, `owned_lines`; `find` now calls `_rank`, with identical logic and candidate order). `cli.py` is done too (`cmd_search`, the `USAGE` entry and dispatch), along with the two allowed registry test edits. Docs and `tests/test_search.py` are not written yet. On the live store, `search cloudflare` works and exits 0/1/2 as specified.

**Options:**
- **A.** Make `find` use the same whole-file blame (`blame_file(...)[N-1]`). The two then agree by construction, and `why` matches what plain `git blame` shows for the file. Cost: `why` output changes on roughly 1% of lines (the commit line, sometimes the top intent), and `why` blames the whole file, which is slower on large files. This breaks "`find`'s output must not change".
- **B (recommended).** Keep one whole-file blame in `search` and `why` exactly as it is. Reword the consistency rule: `why` agrees except where git's `-C -C` copy detection attributes a line differently for the whole file than for a single-line range. Note this under README "Known gaps". The consistency test then runs on a temp repo with no cross-file copies, where agreement is exact.
- **C.** Drop `-C -C` from both paths. This changes `why` output more broadly than A. Not recommended.

Once you pick an option, I'll finish the docs and tests.

**Manager decision (spec issue 2):** option B. Keep the one whole-file blame in `search` and leave `why`/`find` unchanged. The spec consistency rule is reworded with the `-C -C` exception. Add a README "Known gaps" line saying `search` uses a whole-file blame and can occasionally list a line that `why` attributes to another prompt. The consistency test runs on a temp repo without cross-file copies, where agreement must be exact. Finish the docs and tests.

## Implementation notes (round 1)
- **Code (already in the tree from the spec-issue rounds):**
  - `resolve.py`: `_rank` is the single scoring rule. `find` calls it, with the same candidates and order. `blame_file` runs one whole-file `git blame -p -w -C -C`, `file_lines` reads the file once, and `owned_lines` maps each line to the prompt of its top `_rank` match.
  - `cli.py`: `cmd_search`, `_search_args` (usage errors exit 2), `_ranges` and `_snippet`. The `log` prompt rendering moved into `_prompt_summary`, with byte-identical `log` output. `USAGE['search']` comes after `log`. `-h`/`--help` and `help search` go through the existing mechanism.
  - Stamping is in memory (`persist=False`), so the store is never rewritten. This is tested.
- **Docs:**
  - README: `gitmotive search backoff` added to the top example; new quickstart step 6 with sample output; command table row after `log`.
  - README "Known gaps": new line saying the whole-file blame can occasionally list a line that `why` attributes to another prompt (about 1%), per the option B decision.
  - `scripts/docs_src/quickstart.md`: step 6 with `search` examples.
  - Regenerated `site/docs/index.html` with `python3 scripts/gen_docs.py`. `--check` passes.
- **Tests (`tests/test_search.py`, 11 tests):**
  - The temp repo and repo-scope store have no cross-file copies.
  - Covered: AND plus case-insensitive matching across prompt and reasoning, with a snippet only when a term is missing from the prompt; newest first; default limit 10, `--limit`, and `--all` overriding `--limit`; `--file` (relative, absolute, and no match).
  - Exact ranges: `a.py:1-5` for p1, and line 6 moves to p2 after p2 overwrites it.
  - Markers: `(file removed)`, `(no edits)` and `(no lines survive)`.
  - Consistency: for all 9 listed lines, `find(...)[2][0].edit.prompt_id` equals the result's prompt.
  - Exit codes 0, 1 and 2 (7 usage-error forms, which print usage on stderr).
  - Blame calls are counted by patching `resolve.subprocess.run`: exactly 1 per file (a.py, b.py, c.py; the removed file is never blamed).
  - Store bytes unchanged after a search; help entry, `search --help` and the order in `USAGE`.
- The only old-test edits are the two allowed registry lines (`test_cli_meta.py:78`, `test_public_text.py:31`).
- **Verification:**
  - Full test command: all pass.
  - `gen_docs.py --check`: up to date.
  - `audit_public.py --tree --denylist .hq/audit-denylist`: exit 0 (high=0, medium=0, info=2; both info findings are old and in other files).
- **Manual check** on the real store: `PYTHONPATH=. python3 -m gitmotive search cloudflare` exits 0 and prints 10 results (12 with `--all`); `search qwertyzz` prints `no matches` and exits 1. Excerpt:
  ```
  2026-11-13 20:26  9bd6e0c2797f  via claude  model claude-opus-5-5  4 edit(s)
      <agent-message from="a004a78dce8544e8d"> ...
        launch/DEPLOY.md:97-115
        site/_headers  (no lines survive)
        tests/test_deploy_config.py:142-145
        tests/test_site.py:25-27
  ```
- **For the reviewer:** on this repo, many matching prompts are orchestrator or subagent messages. `_prompt_summary` shows them like `log` does: the first 300 characters, wrapped. So some headers show agent-message or pasted-content boilerplate rather than a task title. That is the existing `log` behaviour, which the spec says to reuse, and I did not change it.

## Implementation notes (round 2)
- **[major] snippet visibility (`cli.py` `cmd_search`):**
  - The displayed text is now `_prompt_summary(root, p)`, flattened (whitespace collapsed) and lowercased. The first term not in that text gets a snippet.
  - If that term is in the raw prompt, the snippet is taken from the prompt and labelled `prompt:`. Otherwise it comes from the first edit whose reasoning contains it, labelled `reasoning:` as before.
  - Edge case: `textwrap` can break a hyphenated term across lines (`foo-` / `bar`), so a term that is actually visible may still get a snippet. That is harmless and errs toward showing the hit.
- **[minor] `--` separator:**
  - In `_search_args`, `--` ends options: every later non-blank arg is a term, so `search -- -C --no-verify` works. Options before `--` still apply. `search --` with nothing after it is still a usage error (exit 2).
  - In `main`, the `-h`/`--help` check now looks only at args before `--`, so `search -- -h` searches for "-h". For every command, `--help` before `--`, or with no `--`, works as before.
  - Usage mention: the `USAGE['search']` description now ends "Put -- before a term that starts with -". The usage line itself is unchanged, so the README table and quickstart need no edit. Regenerated `site/docs/index.html`.
- **[minor] blank-line wrap:** left as it is, per the manager.
- **New tests (`tests/test_search.py`, 15 in total):**
  - (a) `test_snippet_for_hit_past_displayed_prompt`: the hit is past char 300 and gets a `prompt: …` snippet. With a visible term plus a hidden one, the snippet is for the hidden one.
  - (b) `test_snippet_for_hit_in_hq_prompt_body`: an hq implement prompt with a temp task file. A hit in the body gets a snippet; a hit in the displayed task title gets none.
  - (c) `test_no_snippet_for_hit_in_displayed_prompt`: the hit is in the first 300 chars, so no snippet is shown, even though the reasoning also contains the term.
  - `test_double_dash_ends_options`: covers `--no-verify`, `-C` and `-h` after `--`; `--all` and `--file` after `--` count as terms; options before `--` still apply; bare `--` exits 2; `--no-verify` without `--` exits 2; and the usage mention.
  - The existing "hit in prompt" assertion now also checks that no `prompt:` line appears.
- **Verification:**
  - Full test command: all pass.
  - `gen_docs.py --check`: up to date.
  - `audit_public.py --tree --denylist .hq/audit-denylist`: exit 0 (high=0, medium=0, info=2, both old findings).
- **Manual check**, `search cloudflare --limit 4` (1.9s): the hand-back results now show where the hit is. Excerpt:
  ```
  2026-11-13 20:26  9bd6e0c2797f  via claude  model claude-opus-5-5  4 edit(s)
      <agent-message from="a004a78dce8544e8d">
      [Subagent hand-back] The text below is the final report of a subagent ...
      prompt: …rity either. The report follows: Source:
      https://developers.cloudflare.com/pages/how-to/web-analytics/ (HTTP 200, read in
      full, no…
        launch/DEPLOY.md:97-115
  ```

## Implementation notes (round 3)
- **[major] `--` split leaked to every command (`cli.py` `main`):** the split now applies only to search: `opts = rest[:rest.index("--")] if cmd == "search" and "--" in rest else rest`. For every other command, `-h`/`--help` anywhere in `rest` prints help again, `--` included, as on HEAD. `search -- -h` still searches for "-h".
- **New test `test_double_dash_help_only_split_for_search` (`tests/test_search.py`, 16 tests in total):**
  - Runs `install -- --help`, `install -- -h`, `stamp -- -h` and `stamp -- --help` in the scratch repo built by `build()`.
  - Each exits 0, prints exactly the `help <cmd>` output, and writes nothing to stderr.
  - A byte snapshot of every file under the repo (including `.git/hooks`) and under HOME is unchanged. The store bytes are unchanged. `.claude/settings.json` and `.git/hooks/post-commit` do not exist.
  - `search -- -h` still exits 1 with `no matches`. The existing `test_double_dash_ends_options` is kept as it is.
  - Checked that the test catches the bug: with the round 2 line put back for a moment, it fails (`install -- --help` printed "wrote …/.claude/settings.json", "wrote …/.git/hooks/post-commit"). The fix is restored.
- **Verification:**
  - Full test command: all pass.
  - `gen_docs.py --check`: up to date.
  - `audit_public.py --tree --denylist .hq/audit-denylist`: exit 0 (high=0, medium=0, info=2, both old findings).
