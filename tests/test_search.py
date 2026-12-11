"""gitmotive search: text matching over prompts + reasoning, newest first, and the file:line ranges
whose top `why` match is still the prompt (one whole-file blame per file)."""
import collections
import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PKG))

from gitmotive import cli, resolve, store  # noqa: E402

FILE_LINE = re.compile(r"^      (\S+):(\d[\d, -]*)$")
HEADER = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d  (\S+)  ")


def git(root, *a):
    return subprocess.run(["git", *a], cwd=root, capture_output=True, text=True, check=True).stdout


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


@contextlib.contextmanager
def scratch():
    """Temp git repo as cwd, temp HOME, repo-scope store; all restored afterwards."""
    saved_cwd, saved_env = os.getcwd(), dict(os.environ)
    with tempfile.TemporaryDirectory() as d:
        root, home = Path(d) / "repo", Path(d) / "home"
        root.mkdir()
        home.mkdir()
        git(root, "init", "-q")
        git(root, "config", "user.email", "t@t")
        git(root, "config", "user.name", "t")
        os.environ["HOME"] = str(home)
        for k in [k for k in os.environ if k.startswith("GITMOTIVE_")]:
            del os.environ[k]
        os.chdir(root)
        try:
            yield root
        finally:
            os.chdir(saved_cwd)
            os.environ.clear()
            os.environ.update(saved_env)


def prompt(root, pid, ts, text, **kw):
    store.append(store.Event(kind="prompt", session="s", ts=ts, id=pid, prompt=text, **kw), root)


def edit(root, eid, pid, ts, file, new, old=None, reasoning=None):
    """Record an edit event and apply it to the working tree (Write when old is None)."""
    path = root / file
    if old is None:
        path.write_text(new)
    else:
        path.write_text(path.read_text().replace(old, new, 1))
    store.append(store.Event(kind="edit", session="s", ts=ts, id=eid, file=file, tool="Edit",
                             prompt_id=pid, old=old, new=new, reasoning=reasoning), root)


def commit(root, msg):
    git(root, "add", "-A")
    git(root, "commit", "-qm", msg)


A_V1 = ("def fetch(url):\n"
        "    for attempt in range(3):\n"
        "        try:\n"
        "            return get(url)\n"
        "        except IOError:\n"
        "            sleep(2 ** attempt)\n")


def build(root):
    """A history with no cross-file copies:
    p1 writes a.py (line 6 later overwritten by p2); p2 also writes b.py; p3's old.py is deleted;
    p4 has no edits; p5's c.py line is wholly replaced by p6. All but p6 mention "retry"."""
    t = store.now() - 10_000
    (root / "a.py").write_text("def fetch(url):\n    return get(url)\n")
    commit(root, "init")
    prompt(root, "p1", t + 1, "Add Retry to fetch()", agent="claude", model="claude-opus-5-5")
    edit(root, "e1", "p1", t + 2, "a.py", A_V1, reasoning="Using exponential BACKOFF so the upstream can recover.")
    commit(root, "retry")
    prompt(root, "p2", t + 3, "tidy the fetch helper")
    edit(root, "e2", "p2", t + 4, "a.py", "            time.sleep(0.5 * 2 ** attempt)\n",
         old="            sleep(2 ** attempt)\n", reasoning="Shorter retry sleep for tests.")
    edit(root, "e3", "p2", t + 5, "b.py", "LIMIT = 10\nNAME = 'fetcher'\n", reasoning="config module")
    commit(root, "tidy")
    prompt(root, "p3", t + 6, "add a legacy shim with retry")
    edit(root, "e4", "p3", t + 7, "old.py", "legacy_shim = True\n")
    commit(root, "shim")
    (root / "old.py").unlink()
    commit(root, "drop shim")
    prompt(root, "p4", t + 8, "retry ideas, no code yet")
    prompt(root, "p5", t + 9, "retry count constant")
    edit(root, "e5", "p5", t + 10, "c.py", "RETRIES = 3\n")
    commit(root, "constant")
    prompt(root, "p6", t + 11, "change the constant")
    edit(root, "e6", "p6", t + 12, "c.py", "RETRIES = 5\n", old="RETRIES = 3\n")
    commit(root, "bump")


def parse(out):
    """Search output -> [(prompt_id, {file: ranges-or-marker})] in printed order."""
    results = []
    for line in out.splitlines():
        m = HEADER.match(line)
        if m:
            results.append((m.group(1), {}))
            continue
        if not results or not line.startswith("      "):
            continue
        m = FILE_LINE.match(line)
        if m:
            results[-1][1][m.group(1)] = m.group(2)
        else:
            body = line.strip()
            if body == "(no edits)":
                results[-1][1]["*"] = body
            else:
                f, marker = body.split("  ", 1)
                results[-1][1][f] = marker
    return results


def expand(ranges):
    out = []
    for part in ranges.split(", "):
        a, _, b = part.partition("-")
        out.extend(range(int(a), int(b or a) + 1))
    return out


def test_and_match_case_insensitive_across_prompt_and_reasoning():
    with scratch() as root:
        build(root)
        # "retry" is in p1's prompt, "backoff" only in its reasoning (different case in both)
        code, out, _ = run(["search", "RETRY", "backoff"])
        assert code == 0, out
        assert [p for p, _ in parse(out)] == ["p1"], out
        assert "via claude  model claude-opus-5-5  1 edit(s)" in out, out
        assert "Add Retry to fetch()" in out, out
        assert "reasoning: Using exponential BACKOFF so the upstream can recover." in out, out
        # hit in reasoning only (p2's prompt has no "retry"): snippet shown
        code, out, _ = run(["search", "retry", "--file", "b.py"])
        assert code == 0 and [p for p, _ in parse(out)] == ["p2"], out
        assert "reasoning: Shorter retry sleep for tests." in out, out
        # hit in the prompt itself: no snippet
        code, out, _ = run(["search", "legacy"])
        assert code == 0 and [p for p, _ in parse(out)] == ["p3"], out
        assert "reasoning:" not in out and "prompt:" not in out, out


def test_snippet_for_hit_past_displayed_prompt():
    """(a) a hit only past char 300 of a plain prompt is invisible in the summary: prompt snippet."""
    with scratch() as root:
        t = store.now() - 1000
        long_text = "Please look at the deploy notes. " + "filler words here. " * 20 + "Then fix the zeppelin cache."
        assert long_text.lower().find("zeppelin") > 300
        prompt(root, "pl", t, long_text)
        code, out, _ = run(["search", "zeppelin"])
        assert code == 0 and [p for p, _ in parse(out)] == ["pl"], out
        assert "prompt: …" in out and "fix the zeppelin cache." in out, out
        assert "reasoning:" not in out, out
        # a term the summary shows, plus one it doesn't: snippet for the hidden one
        code, out, _ = run(["search", "deploy", "zeppelin"])
        assert code == 0 and "zeppelin cache" in out.split("prompt: ", 1)[1], out


def test_snippet_for_hit_in_hq_prompt_body():
    """(b) an hq prompt shows only `[hq …] <task title>`: a hit elsewhere in its body gets a snippet."""
    with scratch() as root:
        (root / ".hq" / "tasks").mkdir(parents=True)
        (root / ".hq" / "tasks" / "07-add-retry.md").write_text("# Task 07: Add retry to fetch\n")
        prompt(root, "ph", store.now() - 100,
               "Implement .hq/tasks/07-add-retry.md, round 1. Mind the zeppelin cache while you are there.")
        code, out, _ = run(["search", "zeppelin"])
        assert code == 0 and [p for p, _ in parse(out)] == ["ph"], out
        assert "[hq implement r1] Task 07: Add retry to fetch" in out, out
        assert "    prompt: " in out and "zeppelin cache" in out.split("prompt: ", 1)[1], out
        code, out, _ = run(["search", "retry"])   # in the displayed title: no snippet
        assert code == 0 and "prompt:" not in out and "reasoning:" not in out, out


def test_no_snippet_for_hit_in_displayed_prompt():
    """(c) a hit inside the first 300 chars of a plain prompt is already on screen: no snippet."""
    with scratch() as root:
        t = store.now() - 1000
        prompt(root, "pv", t, "Fix the zeppelin cache. " + "filler words here. " * 30)
        edit(root, "ev", "pv", t + 1, "z.py", "x = 1\n", reasoning="zeppelin cache is per host")
        code, out, _ = run(["search", "ZEPPELIN"])
        assert code == 0 and [p for p, _ in parse(out)] == ["pv"], out
        assert "prompt:" not in out and "reasoning:" not in out, out


def test_double_dash_ends_options():
    with scratch() as root:
        t = store.now() - 1000
        prompt(root, "pd", t, "run git commit --no-verify -C HEAD and -h for help")
        prompt(root, "pe", t + 1, "unrelated")
        for terms in (["--no-verify"], ["-C"], ["-h"], ["--no-verify", "-C"]):
            code, out, err = run(["search", "--", *terms])
            assert code == 0 and [p for p, _ in parse(out)] == ["pd"], (terms, out, err)
        code, out, _ = run(["search", "--", "-C", "--all"])   # --all after -- is a term, not a match
        assert code == 1 and out == "no matches\n", out
        code, out, _ = run(["search", "--", "--file"])   # "--file" is a term here, not an option
        assert code == 1 and out == "no matches\n", out
        code, out, _ = run(["search", "--limit", "1", "--", "-h", "help"])
        assert code == 0 and [p for p, _ in parse(out)] == ["pd"], out
        assert run(["search", "--"])[0] == 2                          # no terms after --
        assert run(["search", "--no-verify"])[0] == 2                 # without --: still an unknown option
        assert "Put -- before a term that starts with -" in " ".join(cli._usage_entry("search").split())


def test_order_and_ranges_and_markers():
    with scratch() as root:
        build(root)
        code, out, _ = run(["search", "retry"])
        assert code == 0, out
        res = parse(out)
        assert [p for p, _ in res] == ["p5", "p4", "p3", "p2", "p1"], out
        files = dict(res)
        assert files["p1"] == {"a.py": "1-5"}, files["p1"]          # line 6 moved on to p2
        assert files["p2"] == {"a.py": "6", "b.py": "1-2"}, files["p2"]
        assert files["p3"] == {"old.py": "(file removed)"}, files["p3"]
        assert files["p4"] == {"*": "(no edits)"}, files["p4"]
        assert files["p5"] == {"c.py": "(no lines survive)"}, files["p5"]
        assert "p6" not in out


def test_overwritten_line_moves_to_later_prompt():
    with scratch() as root:
        build(root)
        events = store.read_all(root)
        resolve.stamp(root, events, persist=False)
        owned = resolve.owned_lines(root, "a.py", events)
        assert owned == {"p1": [1, 2, 3, 4, 5], "p2": [6]}, owned
        assert resolve.owned_lines(root, "c.py", events) == {"p6": [1]}


def test_consistency_with_find():
    """No cross-file copies here, so every listed line's top `why` match is the listed prompt."""
    with scratch() as root:
        build(root)
        code, out, _ = run(["search", "--all", "e"])   # broad term: every prompt with edits
        assert code == 0, out
        events = store.read_all(root)
        resolve.stamp(root, events, persist=False)
        checked = 0
        for pid, files in parse(out):
            for f, ranges in files.items():
                if f == "*" or ranges.startswith("("):
                    continue
                for n in expand(ranges):
                    top = resolve.find(root, f, n, events)[2][0]
                    assert top.edit.prompt_id == pid, (f, n, pid, top.edit.prompt_id)
                    checked += 1
        assert checked == 9, checked   # a.py 6 + b.py 2 + c.py 1


def test_ranges_collapse():
    assert cli._ranges([1, 2, 3, 7, 9, 10]) == "1-3, 7, 9-10"
    assert cli._ranges([5]) == "5"
    assert cli._ranges([4, 2, 3, 3, 8]) == "2-4, 8"
    assert cli._ranges([1, 3, 5]) == "1, 3, 5"


def test_limit_and_all():
    with scratch() as root:
        t = store.now() - 1000
        for i in range(12):
            prompt(root, f"q{i:02d}", t + i, f"retry idea {i}")
        code, out, _ = run(["search", "retry"])
        ids = [p for p, _ in parse(out)]
        assert code == 0 and ids == [f"q{i:02d}" for i in range(11, 1, -1)], ids   # default 10, newest first
        code, out, _ = run(["search", "retry", "--limit", "3"])
        assert [p for p, _ in parse(out)] == ["q11", "q10", "q09"], out
        code, out, _ = run(["search", "retry", "--limit", "3", "--all"])
        assert len(parse(out)) == 12, out


def test_file_filter():
    with scratch() as root:
        build(root)
        code, out, _ = run(["search", "retry", "--file", "a.py"])
        assert code == 0 and [p for p, _ in parse(out)] == ["p2", "p1"], out
        code, out, _ = run(["search", "retry", "--file", str(root / "c.py")])   # absolute path too
        assert code == 0 and [p for p, _ in parse(out)] == ["p5"], out
        code, out, _ = run(["search", "retry", "--file", "nope.py"])
        assert code == 1 and out == "no matches\n", out


def test_exit_codes():
    with scratch() as root:
        build(root)
        code, out, _ = run(["search", "retry"])
        assert code == 0
        code, out, err = run(["search", "zebra"])
        assert code == 1 and out == "no matches\n", (out, err)
        code, out, err = run(["search", "retry", "zebra"])   # AND: one term missing
        assert code == 1 and out == "no matches\n", out
        for bad in ([], ["--all"], ["retry", "--limit"], ["retry", "--limit", "0"],
                    ["retry", "--limit", "x"], ["retry", "--file"], ["retry", "--bogus"]):
            code, out, err = run(["search", *bad])
            assert code == 2, bad
            assert out == "" and "usage: gitmotive search" in err, (bad, err)


def test_one_blame_per_file():
    with scratch() as root:
        build(root)
        calls = collections.Counter()
        real = resolve.subprocess.run

        def counting(cmd, *a, **kw):
            if len(cmd) > 1 and cmd[0] == "git" and cmd[1] == "blame":
                calls[cmd[-1]] += 1
            return real(cmd, *a, **kw)

        resolve.subprocess.run = counting
        try:
            code, out, _ = run(["search", "--all", "e"])
        finally:
            resolve.subprocess.run = real
        assert code == 0, out
        assert dict(calls) == {"a.py": 1, "b.py": 1, "c.py": 1}, calls


def test_store_untouched():
    with scratch() as root:
        build(root)
        path = store.events_path(root)
        before = path.read_bytes()
        assert run(["search", "retry"])[0] == 0
        assert path.read_bytes() == before


def snapshot(*dirs):
    """Every file under dirs (repo incl. .git/hooks, HOME) with its bytes."""
    return {p: p.read_bytes() for d in dirs for p in sorted(Path(d).rglob("*")) if p.is_file()}


def test_double_dash_help_only_split_for_search():
    """-- ends options for search only: install -- --help and stamp -- -h still print help and
    write nothing (no settings or hook files, store bytes unchanged)."""
    with scratch() as root:
        build(root)
        home = Path(os.environ["HOME"])
        store_bytes = store.events_path(root).read_bytes()
        before = snapshot(root, home)
        for cmd, flag in (("install", "--help"), ("install", "-h"), ("stamp", "-h"), ("stamp", "--help")):
            code, out, err = run([cmd, "--", flag])
            assert code == 0 and err == "", (cmd, flag, err)
            assert out == run(["help", cmd])[1], (cmd, flag, out)
        assert snapshot(root, home) == before
        assert store.events_path(root).read_bytes() == store_bytes
        assert not (root / ".claude" / "settings.json").exists()
        assert not (root / ".git" / "hooks" / "post-commit").exists()
        # search keeps -- as end of options: -h after it is a term, not help
        code, out, _ = run(["search", "--", "-h"])
        assert code == 1 and out == "no matches\n", out


def test_help_entry():
    code, out, _ = run(["help", "search"])
    assert code == 0
    assert out.strip() == cli._usage_entry("search").strip(), out
    assert "gitmotive search <term>... [--file PATH] [--limit N] [--all]" in out
    assert "file:line ranges" in out
    for argv in (["search", "--help"], ["search", "retry", "-h"]):
        code, out2, _ = run(argv)
        assert code == 0 and out2 == out, argv
    assert list(cli.USAGE).index("search") == list(cli.USAGE).index("log") + 1
    assert "gitmotive search" in cli.__doc__


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok {name}")
