"""List, and with --apply remove, disk use the QA workflow can rebuild (#746).

Candidates:
* registered git worktrees whose HEAD adds nothing to --main (default origin/main):
  ``git merge-tree --write-tree <main> HEAD`` yields ``<main>^{tree}``. Ancestry and patch-id
  twins are only quoted in the reason. The tree must also show no change in ``git status
  --porcelain --ignored=matching --untracked-files=all`` apart from ignored paths listed in
  REBUILDABLE_IGNORED_*, have no file marked skip-worktree or assume-unchanged (status does not
  look at those), hold no per-worktree ref (WORKTREE_REFS) and be untouched for 24 h (root dir and
  its entries, HEAD, index, reflog).
  Removal is ``git worktree remove`` without --force, after backup refs: ``refs/qa-reclaimed/<dir
  name>`` at HEAD (detached trees included) and ``refs/qa-reclaimed-reflog/<that name>/<sha12>``
  at every commit of the tree's HEAD reflog that no ref reaches, since the removal deletes that
  reflog. A tree whose backup fails stays; the receipt lists the refs made before the failure.
* inside --qa-root directories whose tickets are all closed: ``tmp/``, ``source/``, ``env/`` and
  ``work-*`` directories and ``pinned-source.tar`` files, at any depth. One holding a checkout
  (a ``.git`` file or directory anywhere below), a bare repository (HEAD, objects/ and refs/ side
  by side) or a registered worktree is kept whole. Evidence inside the others (see ``protected``)
  is kept; only the rest is deleted.

QA directory name -> tickets (top level of --qa-root only):
  ``[a|ui|review|visual][-]<N>[-<N>...]`` followed by ``-<anything>`` or the end of the name,
  every N being 3-4 digits without a leading zero: a633-soon-video -> 633, ui-568 -> 568,
  review-569 -> 569, 378-417-design -> 378 and 417, a-402-442-457 -> 402, 442 and 457. Anything
  else is left alone without being opened: review-645b, review-1211e, review-0105, a3-fixup-x,
  421424-g1, batch-N, day-1212b, ...
  Ticket states come from ``gh issue list``; a number gh does not know counts as open.
  A directory created before any ticket in its name was opened is not that ticket's (review-1211
  is the 11 December review, not #1211) and is skipped; so is one whose creation time cannot be
  read. mtime is no substitute: copying evidence in refreshes it.

Without --apply nothing is changed. --apply judges every item again right before removing it
and appends JSON lines to the receipt: ``"result": "started"`` before the removal, then the
outcome (``removed``, ``partial``, ``failed``), or ``skipped`` when the new verdict is KEEP.
An interrupted removal is the started line without an outcome.
"""
from __future__ import annotations

import argparse
import dataclasses
import fnmatch
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

if __package__:
    from tools import disk_guard
else:
    import disk_guard


@dataclasses.dataclass(frozen=True)
class Ticket:
    state: str
    created: float


Tickets = Callable[[set[int]], dict[int, Ticket]]

# No leading zero: review-0105 is 5 January, and #105 has long been closed (#746).
QA_NAME = re.compile(r'(?:(?:a|ui|review|visual)-?)?([1-9]\d{2,3}(?:-[1-9]\d{2,3})*)(?=-|$)', re.IGNORECASE)
REBUILDABLE_DIRS = {'tmp': 'test tmp', 'source': 'source snapshot', 'env': 'environment copy'}
REBUILDABLE_FILES = {'pinned-source.tar': 'source snapshot tar'}
# All of .zip, although 3.1 GiB of the 12-11 candidates were media-export zips made by pytest
# fixtures: a trace or a recording handed in as evidence is a zip as well (#746).
PROTECTED_SUFFIXES = ('.log', '.out', '.txt', '.md', '.png', '.jpg', '.jpeg', '.webp', '.gif', '.webm', '.mp4',
                      '.zip', '.har', '.html', '.htm', '.xml', '.csv', '.json', '.jsonl', '.patch', '.diff',
                      '.bundle')
# git worktree remove deletes ignored files without asking. Only these may go with a tree; any other
# ignored path (.env, API/.env, data/, assets/, output/, codex-home/, .local/, tmp/, python/Lib/, ...)
# keeps it. Directory names count at any depth, file patterns match the last part.
REBUILDABLE_IGNORED_DIRS = {
    '__pycache__': 'bytecode cache, rewritten on import',
    '.pytest_cache': 'pytest cache',
    'node_modules': 'npm install output; the frontend uses no npm package (.gitignore)',
    '.venv': 'virtualenv, pip install rebuilds it',
    'venv': 'virtualenv, pip install rebuilds it',
}
REBUILDABLE_IGNORED_FILES = {
    '*.pyc': 'bytecode cache',
    '*.pyo': 'bytecode cache',
    '*.pid': 'pid file; the tree has been idle for 24 h',
    'Thumbs.db': 'Windows thumbnail cache',
    '.DS_Store': 'macOS folder cache',
}
REBUILDABLE_IGNORED_ROOTS = {
    'tools/.vendor/': 'download cache of tools/build_portable.py',
}
# A closed ticket's tree can still be in use by a re-check; leave anything touched this recently.
ACTIVE_WINDOW = 3600.0
# A merged, clean worktree may have just been checked out for someone's full run (D:/ff-wt/tia-694-main
# was, minutes after a #746 dry-run listed it). A run only reads the tree, so the window has to cover
# the wait after checkout plus the whole run, not just recent writes.
WORKTREE_IDLE = 24 * 3600.0
# Refs of one worktree alone (a bisect or rebase left half done, a mark set on purpose): rev-list --all
# run inside the tree counts them, and git worktree remove deletes them with the admin dir, so a
# commit only they reach would be lost. Rare enough to keep such a tree rather than back them up.
WORKTREE_REFS = ('refs/worktree/', 'refs/bisect/', 'refs/rewritten/')
BACKUP_REFS = 'refs/qa-reclaimed/'
# Not below BACKUP_REFS: git cannot create a ref inside an existing one (refs/qa-reclaimed/<name>),
# and a sibling <name>-reflog/ would collide with the HEAD backup of a tree named <name>-reflog.
REFLOG_BACKUP_REFS = 'refs/qa-reclaimed-reflog/'


def protected(name: str) -> bool:
    """Evidence that is never deleted, wherever it sits."""
    lower = name.lower()
    return lower.endswith(PROTECTED_SUFFIXES) or lower.startswith(('delivery', 'review', 'ruling'))


def rebuildable_ignored(path: str) -> bool:
    """Whether an ignored path from git status (relative, '/'-separated, dirs end in '/') may be lost."""
    parts = path.rstrip('/').split('/')
    folders = parts if path.endswith('/') else parts[:-1]
    if any(part.lower() in REBUILDABLE_IGNORED_DIRS for part in folders):
        return True
    if not path.endswith('/') and any(fnmatch.fnmatch(parts[-1], pattern) for pattern in REBUILDABLE_IGNORED_FILES):
        return True
    return any((path.rstrip('/') + '/').startswith(root) for root in REBUILDABLE_IGNORED_ROOTS)


def tickets_of(name: str) -> tuple[int, ...] | None:
    match = QA_NAME.match(name)
    return tuple(int(part) for part in match.group(1).split('-')) if match else None


@dataclasses.dataclass
class Item:
    kind: str
    path: Path
    reason: str
    reclaim: bool
    size: int | None = None
    kept: int = 0
    skip: bool = False
    head: str | None = None
    reflog: tuple[str, ...] = ()
    recheck: Callable[[], Item] | None = dataclasses.field(default=None, repr=False, compare=False)


@dataclasses.dataclass
class Sweep:
    size: int = 0
    kept: int = 0
    newest: float = 0.0
    checkouts: list[Path] = dataclasses.field(default_factory=list)
    errors: list[str] = dataclasses.field(default_factory=list)


def _link(entry: os.DirEntry) -> bool:
    return entry.is_symlink() or bool(getattr(entry, 'is_junction', lambda: False)())


def _holds_repository(names: set[str]) -> bool:
    """Whether a directory with these entries is a checkout or a bare repository, which has no .git."""
    # git on Windows takes .GIT for .git.
    folded = {name.casefold() for name in names}
    return '.git' in folded or {'head', 'objects', 'refs'} <= folded


def _few(names: list[str]) -> str:
    return ', '.join(names[:3]) + (' …' if len(names) > 3 else '')


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except PermissionError:
        os.chmod(path, stat.S_IWRITE)
        os.unlink(path)


def sweep(path: Path, apply: bool) -> Sweep:
    """Size (and with ``apply`` delete) everything under ``path`` except protected files, links and
    repositories; also note the newest mtime and every repository."""
    result = Sweep()
    try:
        result.newest = path.lstat().st_mtime
    except OSError as error:
        result.errors.append(f'{path}: {error}')
        return result
    if path.is_file():
        result.size = path.stat().st_size
        if apply:
            try:
                _unlink(str(path))
            except OSError as error:
                result.errors.append(f'{path}: {error}')
        return result

    def visit(directory: str) -> bool:
        empty = True
        try:
            entries = list(os.scandir(directory))
        except OSError as error:
            result.errors.append(f'{directory}: {error}')
            return False
        # Checked here as well as before the item is chosen: a clone made in between must not go.
        if _holds_repository({entry.name for entry in entries}):
            result.checkouts.append(Path(directory))
            return False
        for entry in entries:
            try:
                if _link(entry):
                    empty = False
                    continue
                result.newest = max(result.newest, entry.stat(follow_symlinks=False).st_mtime)
                if entry.is_dir(follow_symlinks=False):
                    if visit(entry.path) and apply:
                        os.rmdir(entry.path)
                    else:
                        empty = False
                elif protected(entry.name):
                    result.kept += 1
                    empty = False
                else:
                    size = entry.stat(follow_symlinks=False).st_size
                    if apply:
                        _unlink(entry.path)
                    result.size += size
            except OSError as error:
                result.errors.append(f'{entry.path}: {error}')
                empty = False
        return empty

    if visit(str(path)) and apply:
        try:
            os.rmdir(path)
        except OSError as error:
            result.errors.append(f'{path}: {error}')
    return result


class Git:
    def __init__(self, repo: Path):
        self.repo = repo

    def run(self, *args: str, cwd: Path | None = None, env: dict[str, str] | None = None,
            stdin: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(['git', '--no-optional-locks', *args], cwd=cwd or self.repo, env=env, input=stdin,
                              capture_output=True, text=True, encoding='utf-8', errors='replace')

    def out(self, *args: str, cwd: Path | None = None) -> str:
        done = self.run(*args, cwd=cwd)
        if done.returncode:
            raise RuntimeError(f'git {" ".join(args)}: {done.stderr.strip()}')
        return done.stdout


def worktrees(git: Git) -> list[dict]:
    entries, current = [], None
    for line in git.out('worktree', 'list', '--porcelain').splitlines():
        if line.startswith('worktree '):
            current = {'path': Path(line[len('worktree '):])}
            entries.append(current)
        elif current is not None and line:
            key, _, value = line.partition(' ')
            current[key] = value or True
    return entries


class MainLine:
    """Whether a commit adds anything to --main, by content."""

    def __init__(self, git: Git, main: str):
        self.git, self.name = git, main
        self.tree = git.out('rev-parse', '--verify', f'{main}^{{tree}}').strip()
        self.commits = set(git.out('rev-list', main).split())
        self.objects = git.out('rev-parse', '--path-format=absolute', '--git-path', 'objects').strip()

    def merged_tree(self, head: str) -> str | None:
        # merge-tree writes the trees it builds; send them to a scratch store so listing leaves the
        # repository as it was, and read everything else through the real one as an alternate.
        with tempfile.TemporaryDirectory(prefix='qa-reclaim-objects-') as scratch:
            env = {**os.environ, 'GIT_OBJECT_DIRECTORY': scratch, 'GIT_ALTERNATE_OBJECT_DIRECTORIES': self.objects}
            done = self.git.run('merge-tree', '--write-tree', self.name, head, env=env)
        # rc 1 is a conflicted merge, anything else a failure (unrelated histories, missing commit).
        fields = done.stdout.split()
        return fields[0] if done.returncode == 0 and fields else None

    def merged_reason(self, head: str) -> str | None:
        # A patch-id twin is no proof: main may have reverted it, and patch-id ignores whitespace (#746).
        if self.merged_tree(head) != self.tree:
            return None
        if head in self.commits:
            how = f'HEAD is in {self.name}'
        else:
            marks = self.git.out('rev-list', '--right-only', '--cherry-mark', f'{self.name}...{head}').split()
            how = (f'all {len(marks)} commits have a patch-id twin in {self.name}'
                   if marks and all(mark.startswith('=') for mark in marks) else 'squashed or rebased')
        return f'merging it into {self.name} changes nothing ({how})'


def last_touched(worktree: Path) -> float:
    """Newest mtime of the worktree root, its direct entries and its admin dir's HEAD, index and reflog."""
    times = [disk_guard.last_change(worktree)]
    try:
        admin = Path(worktree.joinpath('.git').read_text(encoding='utf-8').split('gitdir:', 1)[1].strip())
    except (OSError, IndexError):
        return times[0]
    admin = admin if admin.is_absolute() else worktree / admin
    for name in ('HEAD', 'index', 'logs/HEAD'):
        try:
            times.append(admin.joinpath(name).stat().st_mtime)
        except OSError:
            continue
    return max(times)


def tree_state(git: Git, path: Path) -> tuple[list[str], list[str]]:
    """(changed or untracked paths, ignored paths) of a worktree.

    --untracked-files=all on the command line beats status.showUntrackedFiles=no in any config (#746).
    --ignored=matching names the path an ignore rule matched (node_modules/ once, not every file in it),
    which is what rebuildable_ignored judges."""
    text = git.out('status', '--porcelain', '-z', '--ignored=matching', '--untracked-files=all', cwd=path)
    changes, ignored = [], []
    fields = iter(text.split('\0'))
    for field in fields:
        if not field:
            continue
        code, name = field[:2], field[3:]
        if code == '!!':
            ignored.append(name)
            continue
        changes.append(name)
        if 'R' in code or 'C' in code:
            next(fields, None)
    return changes, ignored


def flagged_files(git: Git, path: Path) -> list[str]:
    """Files marked skip-worktree (tag S) or assume-unchanged (lower-case tag): git status does not
    compare them, so an edit in them is invisible to tree_state, and worktree remove deletes it."""
    text = git.out('ls-files', '-v', '-z', cwd=path)
    return [field[2:] for field in text.split('\0') if field and (field[0] == 'S' or field[0].islower())]


def reflog_only(git: Git, path: Path) -> tuple[str, ...]:
    """Commits of the tree's HEAD reflog that no ref reaches, newest first.

    git worktree remove deletes that reflog with the admin dir, and gc then deletes these commits.
    --all covers branches, tags, backup refs, the HEAD of every worktree and this tree's own
    WORKTREE_REFS, which the removal deletes too: worktree_verdict keeps a tree that has any."""
    entries = list(dict.fromkeys(git.out('log', '-g', '--format=%H', 'HEAD', cwd=path).split()))
    if not entries:
        return ()
    # Command-line --not does not apply to the revisions read from stdin.
    done = git.run('rev-list', '--stdin', '--not', '--all', cwd=path, stdin='\n'.join(entries) + '\n')
    if done.returncode:
        raise RuntimeError(f'git rev-list: {done.stderr.strip()}')
    loose = set(done.stdout.split())
    return tuple(sha for sha in entries if sha in loose)


def worktree_refs(git: Git, path: Path) -> list[str]:
    """The tree's own WORKTREE_REFS; run inside a worktree, for-each-ref lists no other tree's."""
    return git.out('for-each-ref', '--format=%(refname)', *WORKTREE_REFS, cwd=path).split()


def worktree_verdict(git: Git, line: MainLine, here: Path, entry: dict, now: float) -> Item:
    path = entry['path']
    if entry.get('locked'):
        return Item('worktree', path, 'locked', False)
    if entry.get('prunable') or not path.is_dir():
        return Item('worktree', path, 'directory missing (git worktree prune)', False)
    if here.is_relative_to(path.resolve()):
        return Item('worktree', path, 'this command runs inside it', False)
    head = entry.get('HEAD')
    if not head:
        return Item('worktree', path, 'no HEAD', False)
    reason = line.merged_reason(head)
    if not reason:
        return Item('worktree', path, f'merging it into {line.name} changes or conflicts with it ({head[:10]})',
                    False, head=head)
    changes, ignored = tree_state(git, path)
    if changes:
        return Item('worktree', path, f'{reason}, but {len(changes)} uncommitted change(s)', False, head=head)
    lost = [name for name in ignored if not rebuildable_ignored(name)]
    if lost:
        return Item('worktree', path, f'{reason}, but {len(lost)} ignored path(s) not known to be rebuildable: '
                    f'{_few(lost)}', False, head=head)
    flagged = flagged_files(git, path)
    if flagged:
        return Item('worktree', path, f'{reason}, but {len(flagged)} file(s) marked skip-worktree or assume-unchanged: '
                    f'{_few(flagged)}', False, head=head)
    idle = now - last_touched(path)
    if idle < WORKTREE_IDLE:
        return Item('worktree', path, f'{reason}; clean, but touched {idle / 3600:.1f} h ago', False, head=head)
    own = worktree_refs(git, path)
    if own:
        return Item('worktree', path, f'{reason}; clean, but it holds {len(own)} per-worktree ref(s): {_few(own)}',
                    False, head=head)
    try:
        reflog = reflog_only(git, path)
    except RuntimeError as error:
        return Item('worktree', path, f'{reason}; clean, but its reflog could not be read: {error}', False, head=head)
    loose = f'; {len(reflog)} commit(s) only in its reflog, backed up before removal' if reflog else ''
    return Item('worktree', path, f'{reason}; clean{loose}', True, disk_guard.tree_size(path), head=head, reflog=reflog)


def worktree_items(git: Git, main: str, here: Path, entries: list[dict], now: float) -> list[Item]:
    line = MainLine(git, main)

    def judge(entry: dict) -> Item:
        item = worktree_verdict(git, line, here, entry, now)
        target = entry['path'].resolve()

        def recheck() -> Item:
            current = next((other for other in worktrees(git) if other['path'].resolve() == target), None)
            if current is None:
                return Item('worktree', item.path, 'no longer a registered worktree', False)
            return worktree_verdict(git, line, here, current, time.time())

        item.recheck = recheck
        return item

    # The first entry is the main worktree. Verdicts are a few git processes each; run them side by side.
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(judge, [entry for entry in entries[1:] if not entry.get('bare')]))


def _rebuildable(entry: os.DirEntry) -> str | None:
    if entry.is_dir(follow_symlinks=False):
        if entry.name in REBUILDABLE_DIRS:
            return REBUILDABLE_DIRS[entry.name]
        if disk_guard.WORK_DIR.fullmatch(entry.name):
            return 'runner scratch'
    elif entry.is_file(follow_symlinks=False) and entry.name in REBUILDABLE_FILES:
        return REBUILDABLE_FILES[entry.name]
    return None


def _rebuildable_paths(root: Path, registered: list[Path]) -> Iterable[tuple[Path, str]]:
    stack = [root]
    while stack:
        try:
            entries = sorted(os.scandir(stack.pop()), key=lambda entry: entry.name, reverse=True)
        except OSError:
            continue
        # Nothing inside a checkout is a candidate, whatever its name: its tmp/ or env/ may hold
        # ignored or untracked work, and only registered worktrees fall under the worktree rules.
        if _holds_repository({entry.name for entry in entries}):
            continue
        for entry in entries:
            try:
                if _link(entry):
                    continue
                path = Path(entry.path)
                if any(path.is_relative_to(tree) for tree in registered):
                    continue
                label = _rebuildable(entry)
                if label:
                    yield path, label
                elif entry.is_dir(follow_symlinks=False):
                    stack.append(path)
            except OSError:
                continue


def qa_verdict(path: Path, label: str, tickets: str, registered: list[Path], now: float) -> Item:
    if label == 'runner scratch':
        why = disk_guard.abandoned(path, now)
        if why is None:
            return Item('qa', path, f'{tickets}; {label} still owned or recently changed', False)
        label = f'{label}, {why}'
    plan = sweep(path, apply=False)
    # A worktree added since listing has a .git file, which the sweep sees; registered covers
    # the ones whose directory is gone.
    holders = [str(checkout) for checkout in plan.checkouts]
    holders += [f'registered worktree {tree}' for tree in registered if tree.is_relative_to(path) and str(tree) not in holders]
    if holders:
        return Item('qa', path, f'{tickets}; {label} holds {len(holders)} checkout(s): {_few(holders)}', False)
    if plan.errors:
        return Item('qa', path, f'{tickets}; {label} could not be read whole: {plan.errors[0]}', False)
    if not label.startswith('runner scratch') and now - plan.newest < ACTIVE_WINDOW:
        return Item('qa', path, f'{tickets}; {label} changed within the last hour', False)
    return Item('qa', path, f'{tickets}; {label}', True, plan.size, plan.kept)


def birth_time(info, windows: bool = os.name == 'nt') -> float | None:
    birth = getattr(info, 'st_birthtime', None)
    if birth:
        return birth
    # Before 3.12 Windows reported creation only as st_ctime; elsewhere st_ctime is the last metadata change.
    return info.st_ctime if windows else None


def dir_created(path: Path) -> float | None:
    try:
        return birth_time(os.lstat(path))
    except OSError:
        return None


def _not_this_tickets(directory: Path, numbers: tuple[int, ...], known: dict[int, Ticket]) -> str | None:
    created = dir_created(directory)
    if created is None:
        return 'no creation time, so a date-like name cannot be told from a ticket number'
    newer = [number for number in numbers if number in known and created < known[number].created]
    if newer:
        opened = datetime.fromtimestamp(known[newer[0]].created).strftime('%Y-%m-%d %H:%M')
        made = datetime.fromtimestamp(created).strftime('%Y-%m-%d %H:%M')
        return f'dir created {made}, before #{newer[0]} was opened {opened}: the name is not that ticket'
    return None


def qa_items(qa_root: Path, lookup: Tickets, registered: list[Path], now: float) -> tuple[list[Item], list[str]]:
    named, unrecognized = {}, []
    for entry in sorted(os.scandir(qa_root), key=lambda entry: entry.name):
        if not entry.is_dir(follow_symlinks=False) or _link(entry):
            continue
        numbers = tickets_of(entry.name)
        if numbers is None:
            unrecognized.append(entry.name)
        else:
            named[Path(entry.path)] = numbers
    found = lookup({n for ns in named.values() for n in ns})
    known = {number: ticket.state.lower() for number, ticket in found.items()}
    items = []
    for directory, numbers in named.items():
        mismatch = _not_this_tickets(directory, numbers, found)
        if mismatch:
            items.append(Item('qa', directory, mismatch, False, skip=True))
            continue
        tickets = ', '.join(f'#{number} {known.get(number, "unknown")}' for number in numbers)
        if any(known.get(number) != 'closed' for number in numbers):
            items.append(Item('qa', directory, tickets, False))
            continue
        for path, label in _rebuildable_paths(directory, registered):
            item = qa_verdict(path, label, tickets, registered, now)
            item.recheck = (lambda path=path, label=label, tickets=tickets:
                            qa_verdict(path, label, tickets, registered, time.time()))
            items.append(item)
    return items, unrecognized


def gh_tickets(repo: Path) -> Tickets:
    def lookup(numbers: set[int]) -> dict[int, Ticket]:
        if not numbers:
            return {}
        done = subprocess.run(['gh', 'issue', 'list', '--state', 'all', '--limit', '10000',
                               '--json', 'number,state,createdAt'],
                              cwd=repo, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=300)
        if done.returncode:
            raise RuntimeError(f'gh issue list: {done.stderr.strip()}')
        return {row['number']: Ticket(row['state'], datetime.fromisoformat(row['createdAt']).timestamp())
                for row in json.loads(done.stdout) if row['number'] in numbers}
    return lookup


def mib_text(size: int | None) -> str:
    if size is None:
        return ''
    return disk_guard.gib(size) if size >= disk_guard.GIB else f'{size / 2 ** 20:.1f} MiB'


def _pin(git: Git, ref: str, sha: str) -> str | None:
    """Create ``ref`` at ``sha``, or accept it already there; never move it. The error otherwise."""
    # The empty old value makes update-ref fail when the ref already exists.
    done = git.run('update-ref', ref, sha, '')
    if done.returncode == 0 or git.run('rev-parse', '--verify', '-q', ref).stdout.strip() == sha:
        return None
    return done.stderr.strip() or f'update-ref {ref} failed'


def backup_refs(git: Git, item: Item) -> tuple[list[str], str | None]:
    """Pin ``refs/qa-reclaimed/<dir name>`` at the tree's HEAD, then ``refs/qa-reclaimed-reflog/<that
    name>/<sha12>`` at each commit only its reflog holds. (refs pinned, error): an error stops the
    pinning, and the tree must then stay."""
    name = re.sub(r'\.{2,}', '.', re.sub(r'[^A-Za-z0-9._-]+', '_', item.path.name)).strip('.') or 'worktree'
    name = name + '_' if name.endswith('.lock') else name
    error = None
    for head_ref in (BACKUP_REFS + name, f'{BACKUP_REFS}{name}-{item.head[:12]}'):
        error = _pin(git, head_ref, item.head)
        if error is None:
            break
    else:
        return [], f'no backup ref for {item.path}: {error}'
    refs = [head_ref]
    for sha in item.reflog:
        ref = f'{REFLOG_BACKUP_REFS}{head_ref[len(BACKUP_REFS):]}/{sha[:12]}'
        error = _pin(git, ref, sha)
        if error:
            return refs, f'no backup ref for reflog commit {sha[:12]} of {item.path}: {error}'
        refs.append(ref)
    return refs, None


def remove(git: Git, item: Item) -> tuple[str, str | None, int, int]:
    """(result, error, bytes freed, protected files kept)."""
    if item.kind == 'worktree':
        # Without --force git refuses tracked changes and untracked files but deletes ignored files
        # silently; worktree_verdict has let through only REBUILDABLE_IGNORED_* ones.
        done = git.run('worktree', 'remove', str(item.path))
        if done.returncode:
            return 'failed', done.stderr.strip(), 0, 0
        # git reports success even when it could not delete something below the tree, e.g. a junction.
        if os.path.lexists(item.path):
            left = disk_guard.tree_size(item.path)
            return ('partial', f'{item.path} still exists after git worktree remove ({mib_text(left)} left)',
                    max((item.size or 0) - left, 0), 0)
        return 'removed', None, item.size or 0, 0
    result = sweep(item.path, apply=True)
    problems = result.errors + [f'{checkout}: checkout left alone' for checkout in result.checkouts]
    if problems:
        return 'partial', '; '.join(problems[:5]), result.size, result.kept
    return 'removed', None, result.size, result.kept


def _apply(git: Git, chosen: list[Item], receipt: Path) -> bool:
    """Remove what still holds up; True when every removal went through."""
    ok = True
    with receipt.open('a', encoding='utf-8') as handle:
        def note(record: dict) -> None:
            stamp = {'time': datetime.now(timezone.utc).isoformat(timespec='seconds')}
            handle.write(json.dumps({**stamp, **record}, ensure_ascii=False) + '\n')
            handle.flush()
            os.fsync(handle.fileno())

        for planned in chosen:
            try:
                item = planned.recheck() if planned.recheck else planned
            except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                item = dataclasses.replace(planned, reclaim=False, reason=f'could not be judged again: {error}')
            base = {'kind': item.kind, 'path': str(item.path), 'reason': item.reason}
            if item.head:
                base['head'] = item.head
            if not item.reclaim:
                note({**base, 'result': 'skipped'})
                print(f'skipped: {item.path} ({item.reason})')
                continue
            if item.kind == 'worktree':
                refs, error = backup_refs(git, item)
                base.update(backup_ref=refs[0] if refs else None, reflog_backups=len(refs[1:]), reflog_refs=refs[1:])
                if error:
                    note({**base, 'result': 'failed', 'error': error})
                    print(f'failed: {item.path} ({error})')
                    ok = False
                    continue
            note({**base, 'planned_bytes': item.size or 0, 'result': 'started'})
            result, error, freed, kept = remove(git, item)
            ok = ok and result == 'removed'
            note({**base, 'bytes': freed, 'kept_protected': kept, 'result': result, **({'error': error} if error else {})})
            print(f'{result}: {item.path}' + (f' ({error})' if error else ''))
    return ok


def _qa_reclaim_main(argv: list[str] | None = None, *, tickets: Tickets | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1],
                        help='any checkout of the repository (worktrees are shared)')
    parser.add_argument('--main', default='origin/main', help='what counts as merged (not fetched here)')
    parser.add_argument('--qa-root', type=Path, help='QA evidence root, e.g. D:/ff-qa; omitted = no QA scan')
    parser.add_argument('--no-worktrees', action='store_true')
    parser.add_argument('--apply', action='store_true', help='remove the RECLAIM items (default: list only)')
    parser.add_argument('--receipt', type=Path, help='JSON-lines receipt (default <qa-root>/qa-reclaim-receipts.jsonl)')
    parser.add_argument('--verbose', action='store_true', help='also list QA dirs without a ticket number')
    args = parser.parse_args(argv)
    if args.apply and not (args.receipt or args.qa_root):
        parser.error('--apply needs --receipt (or --qa-root for the default receipt)')
    git = Git(args.repo.resolve())
    items: list[Item] = []
    unrecognized: list[str] = []
    now = time.time()
    try:
        entries = worktrees(git)
        if not args.no_worktrees:
            items += worktree_items(git, args.main, Path.cwd().resolve(), entries, now)
        if args.qa_root:
            registered = [entry['path'].resolve() for entry in entries]
            found, unrecognized = qa_items(args.qa_root.resolve(), tickets or gh_tickets(git.repo), registered, now)
            items += found
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as error:
        print(f'qa_reclaim: {error}', file=sys.stderr)
        return 2

    print('qa_reclaim: ' + ('removing RECLAIM items' if args.apply else 'list only; --apply removes RECLAIM items'))
    for item in sorted(items, key=lambda item: (not item.reclaim, item.kind, str(item.path))):
        kept = f'; keeps {item.kept} protected file(s)' if item.kept else ''
        verdict = 'RECLAIM' if item.reclaim else 'SKIP' if item.skip else 'KEEP'
        print(f'{verdict:<8}{mib_text(item.size):>11}  {item.kind:<9}{item.path}  '
              f'({item.reason}{kept})')
    if args.verbose:
        for name in unrecognized:
            print(f'{"SKIP":<8}{"":>11}  {"qa":<9}{args.qa_root / name}  (no ticket number in name)')
    chosen = [item for item in items if item.reclaim]
    for kind in ('worktree', 'qa'):
        group = [item for item in chosen if item.kind == kind]
        print(f'reclaimable {kind}: {len(group)} item(s), {mib_text(sum(item.size or 0 for item in group)) or "0 MiB"}')
    print(f'reclaimable total: {mib_text(sum(item.size or 0 for item in chosen)) or "0 MiB"}')
    if args.qa_root:
        print(f'left alone: {len(unrecognized)} QA dir(s) without a ticket number'
              + ('' if args.verbose else ' (--verbose lists them)')
              + f', {sum(item.skip for item in items)} whose name is not their ticket (listed as SKIP)')
    if not args.apply:
        return 0

    receipt = args.receipt or args.qa_root / 'qa-reclaim-receipts.jsonl'
    ok = _apply(git, chosen, receipt)
    print(f'receipt: {receipt}')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(_qa_reclaim_main())
