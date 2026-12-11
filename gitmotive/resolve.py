"""Resolve a file:line to the intent that produced it."""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import store

TRIVIAL = re.compile(r"^[\s{}()\[\];,]*$")


@dataclass
class BlameInfo:
    commit: str
    orig_file: str
    orig_line: int
    author: str
    author_time: int
    summary: str


def blame_line(root: Path, file: str, line: int) -> Optional[BlameInfo]:
    try:
        out = subprocess.run(
            ["git", "blame", "-p", "-w", "-C", "-C", "-L", f"{line},{line}", "--", file],
            cwd=root, capture_output=True, text=True, check=True,
        ).stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    lines = out.splitlines()
    if not lines:
        return None
    head = lines[0].split()
    commit, orig_line = head[0], int(head[1])
    meta = {}
    for l in lines[1:]:
        if l.startswith("\t"):
            break
        k, _, v = l.partition(" ")
        meta[k] = v
    return BlameInfo(
        commit=commit,
        orig_file=meta.get("filename", file),
        orig_line=orig_line,
        author=meta.get("author", ""),
        author_time=int(meta.get("author-time", "0") or 0),
        summary=meta.get("summary", ""),
    )


def line_text(root: Path, file: str, line: int) -> Optional[str]:
    p = root / file
    try:
        with p.open(encoding="utf-8", errors="replace") as f:
            for i, l in enumerate(f, 1):
                if i == line:
                    return l.rstrip("\n")
    except OSError:
        return None
    return None


def _contains_line(hay: Optional[str], needle: str) -> bool:
    if not hay:
        return False
    n = needle.strip()
    if not n or TRIVIAL.match(n) or len(n) < 4:
        return False
    return any(l.strip() == n for l in hay.splitlines())


@dataclass
class Match:
    edit: store.Event
    prompt: Optional[store.Event]
    score: int
    why: str


def _files_for(file: str, bl: Optional[BlameInfo]) -> set[str]:
    files = {file}
    if bl:
        files.add(bl.orig_file)
    return files


def _rank(edits, by_id: dict[str, store.Event], bl: Optional[BlameInfo], text: Optional[str]) -> list[Match]:
    """Score candidate edits for one line (the single scoring rule shared by find and owned_lines).

    `edits` are the edit events on the line's file (and blame's original file), in store order.
    """
    uncommitted = bl is not None and bl.commit.startswith("0" * 40)
    candidates: list[Match] = []
    for e in edits:
        score, reasons = 0, []
        if bl and not uncommitted and e.commit == bl.commit:
            score += 100
            reasons.append("same commit")
        if text and _contains_line(e.new, text):
            score += 50
            reasons.append("line text in edit")
        if uncommitted and e.commit is None:
            score += 10
            reasons.append("uncommitted")
        if score == 0:
            continue
        candidates.append(Match(edit=e, prompt=by_id.get(e.prompt_id or ""), score=score, why=", ".join(reasons)))
    candidates.sort(key=lambda m: (m.score, m.edit.ts), reverse=True)
    return candidates


def find(root: Path, file: str, line: int, events: Optional[list[store.Event]] = None) -> tuple[Optional[BlameInfo], str | None, list[Match]]:
    events = events if events is not None else store.read_all(root)
    by_id = {e.id: e for e in events}
    bl = blame_line(root, file, line)
    text = line_text(root, file, line)
    files = _files_for(file, bl)
    edits = [e for e in events if e.kind == "edit" and e.file in files]
    return bl, text, _rank(edits, by_id, bl, text)


def blame_file(root: Path, file: str) -> Optional[list[BlameInfo]]:
    """One `git blame -p -w -C -C` over the whole file: one BlameInfo per line (index 0 = line 1).

    Same flags as blame_line, so each entry matches what blame_line(root, file, n) returns.
    None when blame fails (untracked or missing file, not a repo).
    """
    try:
        out = subprocess.run(
            ["git", "blame", "-p", "-w", "-C", "-C", "--", file],
            cwd=root, capture_output=True, text=True, check=True,
        ).stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    # Porcelain: each line is a header `<sha> <orig> <final> [<n>]`, the commit's metadata the first
    # time it appears (filename also when the commit touched several paths), then `\t<content>`.
    commit_meta: dict[str, dict[str, str]] = {}
    result: list[BlameInfo] = []
    head: Optional[list[str]] = None
    meta: dict[str, str] = {}
    for l in out.splitlines():
        if head is None:
            head = l.split()
            meta = {}
            continue
        if l.startswith("\t"):
            commit, orig_line = head[0], int(head[1])
            m = commit_meta.setdefault(commit, {})
            m.update(meta)
            result.append(BlameInfo(
                commit=commit,
                orig_file=meta.get("filename", m.get("filename", file)),
                orig_line=orig_line,
                author=m.get("author", ""),
                author_time=int(m.get("author-time", "0") or 0),
                summary=m.get("summary", ""),
            ))
            head = None
            continue
        k, _, v = l.partition(" ")
        meta[k] = v
    return result


def file_lines(root: Path, file: str) -> Optional[list[str]]:
    """The working-tree text of `file`, read the same way as line_text."""
    try:
        with (root / file).open(encoding="utf-8", errors="replace") as f:
            return [l.rstrip("\n") for l in f]
    except OSError:
        return None


def owned_lines(root: Path, file: str, events: list[store.Event]) -> dict[str, list[int]]:
    """Map prompt_id -> current line numbers of `file` whose top `find` match is one of its edits.

    One blame call and one read for the whole file; scoring is find's (_rank), so for every line
    listed under P, find(root, file, n, events)[2][0].edit.prompt_id == P. Lines whose top edit has
    no prompt_id are left out.
    """
    by_id = {e.id: e for e in events}
    blames = blame_file(root, file)
    texts = file_lines(root, file) or []
    edits_cache: dict[frozenset, list[store.Event]] = {}
    owned: dict[str, list[int]] = {}
    for n, text in enumerate(texts, 1):
        bl = blames[n - 1] if blames is not None and n <= len(blames) else None
        files = frozenset(_files_for(file, bl))
        if files not in edits_cache:
            edits_cache[files] = [e for e in events if e.kind == "edit" and e.file in files]
        matches = _rank(edits_cache[files], by_id, bl, text)
        if matches and matches[0].edit.prompt_id:
            owned.setdefault(matches[0].edit.prompt_id, []).append(n)
    return owned


def siblings(events: list[store.Event], prompt_id: Optional[str]) -> list[str]:
    if not prompt_id:
        return []
    seen, out = set(), []
    for e in events:
        if e.kind == "edit" and e.prompt_id == prompt_id and e.file and e.file not in seen:
            seen.add(e.file)
            out.append(e.file)
    return out


def stamp(root: Path, events: list[store.Event], persist: bool = True) -> int:
    """Attach each unstamped edit to the first commit after it that touched its file.

    Mutates the in-memory events. With persist=True and at least one stamp, rewrites the store;
    with persist=False the store file is never touched. Returns the number of edits stamped.
    """
    pending = [e for e in events if e.kind == "edit" and e.commit is None and e.file]
    if not pending:
        return 0
    n = 0
    cache: dict[str, list[tuple[int, str]]] = {}
    for e in pending:
        if e.file not in cache:
            try:
                out = subprocess.run(
                    ["git", "log", "--format=%ct %H", f"--since=@{int(min(x.ts for x in pending if x.file == e.file)) - 5}", "--", e.file],
                    cwd=root, capture_output=True, text=True, check=True).stdout
                # git log is newest-first; reverse to oldest-first, keep git order on equal timestamps
                cache[e.file] = [(int(a), b) for a, b in (l.split() for l in out.splitlines() if l.strip())][::-1]
            except (subprocess.CalledProcessError, ValueError):
                cache[e.file] = []
        for ctime, sha in cache[e.file]:
            if ctime < int(e.ts) - 5:
                continue
            if not _commit_has(root, sha, e.file, e.new, e.old):
                continue
            e.commit = sha
            n += 1
            break
    if n and persist:
        store.rewrite_all(events, root)
    return n


def _blob_lines(root: Path, rev: str, file: str) -> set[str] | None:
    try:
        out = subprocess.run(["git", "show", f"{rev}:{file}"], cwd=root, capture_output=True, text=True, check=True).stdout
    except subprocess.CalledProcessError:
        return None
    return {l.strip() for l in out.splitlines()}


def _commit_has(root: Path, sha: str, file: str, new: str | None, old: str | None = None) -> bool:
    """True if this commit *introduced* a line from the edit: present at sha, absent at sha^."""
    probes = [l.strip() for l in (new or "").splitlines() if len(l.strip()) >= 4]
    if not probes:
        return True
    cur = _blob_lines(root, sha, file)
    if cur is None:
        return False
    parent = _blob_lines(root, f"{sha}^", file) or set()
    # every introduced line must be present, and at least one must be absent from the parent
    return all(p in cur for p in probes) and any(p not in parent for p in probes)
