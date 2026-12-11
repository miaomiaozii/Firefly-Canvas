"""#746: qa_reclaim lists by default, removes only rebuildable disk use and never evidence."""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
import types
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tools import disk_guard, qa_reclaim

VANISHED_PID = 2 ** 31 - 4
OLD = time.time() - 2 * 24 * 3600
STATES = {633: 'CLOSED', 568: 'CLOSED', 569: 'CLOSED', 570: 'OPEN', 378: 'CLOSED', 417: 'OPEN'}
GITIGNORE = '.env\n__pycache__/\n*.py[cod]\n*.pid\nnode_modules/\ntools/.vendor/\ndata/\ntmp/\n'
# Worktree name -> commit it checks out, detached: a removed detached tree leaves nothing but the backup refs.
# 'nested' (inside a QA tmp/) is also the tree with a tracked edit.
WORKTREES = {'merged': 'ff', 'secrets': 'ff', 'untracked': 'ff~1', 'fresh': 'main', 'nested': 'ff~1', 'flagged': 'ff',
             'marked': 'ff'}
# 'merged' leaves a commit that only its reflog holds; 'flagged' hides its edits from git status;
# 'marked' has refs of its own, as a bisect or a rebase -r left half done does.
AFTER_ADD = {
    'merged': [('commit', '-q', '--allow-empty', '-m', 'precious'), ('checkout', '-q', '--detach', 'ff')],
    'flagged': [('update-index', '--skip-worktree', 'ff.txt', '--no-skip-worktree', '--assume-unchanged', 'base.txt')],
    'marked': [('update-ref', 'refs/worktree/keep', 'HEAD'), ('update-ref', 'refs/bisect/bad', 'HEAD'),
               ('update-ref', 'refs/rewritten/onto', 'HEAD')],
}
EVIDENCE = ['shot.png', 'frame.JPG', 'thumb.webp', 'result.json', 'events.jsonl', 'pytest.log', 'DELIVERY-DRAFT.md',
            'REVIEW.md', 'RULING-r2.md', 'video.webm', 'trace.zip', 'report.txt', 'NOTES.md', 'junit.xml', 'samples.csv',
            'fix.patch', 'progress.out']


@pytest.fixture(scope='module', autouse=True)
def isolated_git(tmp_path_factory):
    config = tmp_path_factory.mktemp('git-config') / 'gitconfig'
    config.write_text('', encoding='utf-8')
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv('GIT_CONFIG_GLOBAL', str(config))
        patch.setenv('GIT_CONFIG_NOSYSTEM', '1')
        for role in ('AUTHOR', 'COMMITTER'):
            patch.setenv(f'GIT_{role}_NAME', 'reclaim test')
            patch.setenv(f'GIT_{role}_EMAIL', 'reclaim@test.invalid')
        yield


@pytest.fixture(scope='module')
def origin_repo(tmp_path_factory) -> Path:
    """main, origin/main and the branches, built once and never changed: the worktree test works on a copy."""
    repo = tmp_path_factory.mktemp('origin').resolve() / 'repo'
    repo.mkdir()
    run_git(repo, 'init', '-q', '-b', 'main')
    # Bytes, not text: Windows text mode would turn the stream's LF into CRLF.
    subprocess.run(['git', 'fast-import', '--quiet'], cwd=repo, input=fast_import_stream().encode(), check=True)
    return repo


@pytest.fixture(scope='module')
def shared_qa(tmp_path_factory) -> dict[str, Path]:
    """QA tree for the tests that must not change it."""
    return build_qa(tmp_path_factory.mktemp('shared-qa').resolve())


def run_git(cwd: Path, *args: str) -> str:
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def write(path: Path, text: str = 'x' * 1000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def backdate(root: Path) -> None:
    for path in sorted(root.rglob('*'), reverse=True):
        os.utime(path, (OLD, OLD))
    os.utime(root, (OLD, OLD))


def file_snapshot(root: Path) -> list[tuple[str, int]]:
    return sorted((str(path.relative_to(root)), path.stat().st_size if path.is_file() else -1)
                  for path in root.rglob('*'))


def fast_import_stream() -> str:
    """base on main; ff, pick, squash (two commits), open, reverted and indent branch off it. main then
    fast-forwards to ff, cherry-picks pick, squash-merges squash, cherry-picks reverted and reverts it,
    and commits indent's change with other indentation; origin/main = main."""
    stamp = 1_700_000_000
    parts = []

    def commit(ref: str, mark: int, parent: int | None, message: str, files: dict[str, str]) -> None:
        nonlocal stamp
        stamp += 60
        parts.append(f'commit {ref}\nmark :{mark}\ncommitter reclaim test <reclaim@test.invalid> {stamp} +0000\n'
                     f'data {len(message)}\n{message}\n' + (f'from :{parent}\n' if parent else ''))
        for name, text in files.items():
            parts.append(f'M 100644 inline {name}\ndata {len(text.encode())}\n{text}\n')

    base = {f'{name}.txt': f'{name}\n' for name in ('base', 'ff', 'pick', 'squash', 'open')}
    commit('refs/heads/main', 1, None, 'base', {**base, 'reverted.txt': 'original\n', 'indent.py': 'x = 1\n',
                                                '.gitignore': GITIGNORE})
    commit('refs/heads/ff', 2, 1, 'ff change', {'ff.txt': 'ff changed\n'})
    commit('refs/heads/pick', 3, 1, 'pick change', {'pick.txt': 'pick changed\n'})
    commit('refs/heads/squash', 4, 1, 'squash one', {'squash.txt': 'squash one\n'})
    commit('refs/heads/squash', 5, 4, 'squash two', {'squash.txt': 'squash two\n'})
    commit('refs/heads/open', 6, 1, 'open change', {'open.txt': 'open changed\n'})
    commit('refs/heads/reverted', 9, 1, 'reverted change', {'reverted.txt': 'changed\n'})
    commit('refs/heads/indent', 10, 1, 'indent change', {'indent.py': 'x = 1\nif x:\n  print(x)\n'})
    commit('refs/heads/main', 7, 2, 'pick change (cherry picked)', {'pick.txt': 'pick changed\n'})
    commit('refs/heads/main', 8, 7, 'squashed', {'squash.txt': 'squash two\n'})
    commit('refs/heads/main', 11, 8, 'reverted change (cherry picked)', {'reverted.txt': 'changed\n'})
    commit('refs/heads/main', 12, 11, 'Revert "reverted change"', {'reverted.txt': 'original\n'})
    commit('refs/heads/main', 13, 12, 'indent change, four spaces', {'indent.py': 'x = 1\nif x:\n    print(x)\n'})
    parts.append('reset refs/remotes/origin/main\nfrom :13\n')
    return ''.join(parts)


def add_worktrees(origin_repo: Path, root: Path, qa: Path) -> dict[str, Path]:
    """A private copy of origin_repo with every WORKTREES tree, 'nested' inside a QA tmp/; all but
    'fresh' look idle for two days. The copy hides untracked files from plain git status."""
    repo = root / 'repo'
    shutil.copytree(origin_repo, repo)
    with (repo / '.git' / 'config').open('a', encoding='utf-8') as config:
        config.write('[status]\n\tshowUntrackedFiles = no\n')
    trees = {name: root / f'wt-{name}' for name in WORKTREES}
    trees['nested'] = qa / 'a633-video' / 'runs' / 'tmp' / 'wt-nested'

    def add(name: str) -> None:
        run_git(repo, 'worktree', 'add', '-q', '--detach', str(trees[name]), WORKTREES[name])
        for args in AFTER_ADD.get(name, ()):
            run_git(trees[name], *args)

    # git gives every worktree its own admin dir, so adds of distinct paths may overlap.
    with ThreadPoolExecutor(max_workers=len(trees)) as pool:
        list(pool.map(add, trees))
    for name in ('__pycache__/m.cpython-312.pyc', 'tools/__pycache__/t.cpython-312.pyc', 'node_modules/pkg/index.js',
                 'tools/.vendor/python-embed.zip', 'server.pid'):
        write(trees['merged'] / name)
    for name in ('.env', 'API/.env', 'data/projects.json', 'tmp/notes.md'):
        write(trees['secrets'] / name, 'mine\n')
    write(trees['untracked'] / 'notes.txt', 'new\n')
    write(trees['nested'] / 'base.txt', 'edited\n')
    for name in ('ff.txt', 'base.txt'):
        write(trees['flagged'] / name, 'mine\n')
    for name, tree in trees.items():
        if name != 'fresh':
            backdate_worktree(tree)
    return {'repo': repo, **trees}


def backdate_worktree(tree: Path) -> None:
    admin = Path(tree.joinpath('.git').read_text(encoding='utf-8').split('gitdir:', 1)[1].strip())
    for path in (*tree.iterdir(), tree, admin / 'HEAD', admin / 'index', admin / 'logs' / 'HEAD'):
        os.utime(path, (OLD, OLD))


def build_qa(root: Path) -> dict[str, Path]:
    qa = root / 'qa'
    host = socket.gethostname()
    paths = {
        'top_delivery': write(qa / 'a633-video' / 'DELIVERY.md'),
        'top_log': write(qa / 'a633-video' / 'run.log'),
        'tmp_blob': write(qa / 'a633-video' / 'final-runs' / 'auto' / 'tmp' / 'blob.bin'),
        'tmp_deep': write(qa / 'a633-video' / 'final-runs' / 'auto' / 'tmp' / 'pytest-0' / 'deep.bin'),
        'checkout_tmp': write(qa / 'a633-video' / 'checkout' / 'tmp' / 'blob.bin'),
        'source_file': write(qa / 'ui-568' / 'native' / 'run1' / 'source' / 'app.py'),
        'tar': write(qa / 'ui-568' / 'native' / 'run1' / 'pinned-source.tar'),
        'run_json': write(qa / 'ui-568' / 'native' / 'run1' / 'report.json'),
        'env_file': write(qa / 'review-569' / 'env' / 'python.exe'),
        'dead_blob': write(qa / 'review-569' / 'full' / 'lbl' / 'work-dead0001' / 'run-s0' / 'blob.bin'),
        'live_blob': write(qa / 'review-569' / 'full' / 'lbl' / 'work-live0001' / 'run-s0' / 'blob.bin'),
        'open_tmp': write(qa / 'review-570' / 'tmp' / 'blob.bin'),
        'half_open_tmp': write(qa / '378-417-design' / 'tmp' / 'blob.bin'),
        'unknown_tmp': write(qa / 'review-999' / 'tmp' / 'blob.bin'),
        'unrecognized_tmp': write(qa / 'review-645b' / 'tmp' / 'blob.bin'),
        'date_tmp': write(qa / 'review-0105' / 'tmp' / 'blob.bin'),
        'unnamed_tmp': write(qa / 'notes' / 'tmp' / 'blob.bin'),
    }
    paths['evidence'] = [write(qa / 'a633-video' / 'final-runs' / 'auto' / 'tmp' / 'pytest-0' / name)
                         for name in EVIDENCE]
    paths['evidence'] += [write(qa / 'ui-568' / 'native' / 'run1' / 'source' / 'static' / 'logo.png'),
                          write(qa / 'review-569' / 'full' / 'lbl' / 'work-dead0001' / 'run-s0.log')]
    write(qa / 'a633-video' / 'checkout' / '.git', 'gitdir: elsewhere\n')
    write(paths['dead_blob'].parents[1] / disk_guard.OWNER_FILE,
          json.dumps({'pid': VANISHED_PID, 'started': 1.0, 'host': host}))
    backdate(qa)
    disk_guard.claim_work_dir(paths['live_blob'].parents[1], label='lbl')
    paths['recent_tmp'] = write(qa / 'a633-video' / 'final-runs' / 'now' / 'tmp' / 'blob.bin')
    paths['qa'] = qa
    return paths


def tickets_opened_long_ago() -> dict[int, qa_reclaim.Ticket]:
    return {number: qa_reclaim.Ticket(state, 0.0) for number, state in STATES.items()}


def lookup_from(table: dict[int, qa_reclaim.Ticket], asked: set[int] | None = None):
    def lookup(numbers: set[int]) -> dict[int, qa_reclaim.Ticket]:
        if asked is not None:
            asked.update(numbers)
        return {number: ticket for number, ticket in table.items() if number in numbers}
    return lookup


def reclaim(capsys, *args: str, tickets=None) -> tuple[int, str, set[int]]:
    asked: set[int] = set()
    lookup = lookup_from(tickets_opened_long_ago() if tickets is None else tickets, asked)
    rc = qa_reclaim._qa_reclaim_main(list(args), tickets=lookup)
    return rc, capsys.readouterr().out, asked


def receipt_records(receipt: Path) -> list[dict]:
    return [json.loads(line) for line in receipt.read_text(encoding='utf-8').splitlines()]


def born(path: Path) -> float:
    info = os.lstat(path)
    return getattr(info, 'st_birthtime', None) or info.st_ctime


def line_for(out: str, path: Path) -> str:
    matches = [line for line in out.splitlines() if f'{path}  (' in line]
    assert len(matches) == 1, (path, out)
    return matches[0]


@pytest.mark.parametrize(('name', 'tickets'), [
    ('a633-soon-video-model-header', (633,)), ('ui-568', (568,)), ('review-569', (569,)),
    ('378-417-design', (378, 417)), ('a-402-442-457', (402, 442, 457)), ('a367-step3', (367,)),
    ('412-stage0', (412,)), ('visual-571', (571,)),
    ('review-645b', None), ('review-1211e', None), ('a3-fixup-final', None), ('a4-394', None),
    ('421424-g1', None), ('batch-12-3-4', None), ('D4-D9', None), ('notes', None), ('stash-backup', None),
    ('review-0105', None), ('ui-0568', None), ('0633-video', None), ('day-1212b', None),
])
def test_qa_dir_names_map_to_tickets(name, tickets):
    assert qa_reclaim.tickets_of(name) == tickets


def test_evidence_names_are_protected():
    for name in ('DELIVERY.md', 'delivery-draft.md', 'gate.log', 'a.PNG', 'b.jpg', 'c.jpeg', 'd.webp', 'e.gif',
                 'result.json', 'events.jsonl', 'REVIEW.md', 'RULING.txt', 'review-notes.md', 'notes.md',
                 'video.webm', 'clip.mp4', 'trace.zip', 'export.zip', 'report.txt', 'junit.xml', 'samples.csv',
                 'fix.patch', 'a.diff', 'report.html', 'net.har', 'progress.out', 'all.bundle'):
        assert qa_reclaim.protected(name), name
    for name in ('blob.bin', 'pinned-source.tar', 'app.py', 'python.exe', 'cache.db'):
        assert not qa_reclaim.protected(name), name


def test_merged_means_merging_head_into_main_changes_nothing(origin_repo):
    names = ['ff', 'pick', 'squash', 'open', 'reverted', 'indent']
    shas = run_git(origin_repo, 'rev-parse', *names).split()
    before = file_snapshot(origin_repo)
    line = qa_reclaim.MainLine(qa_reclaim.Git(origin_repo), 'origin/main')

    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        verdicts = dict(zip(names, pool.map(line.merged_reason, shas)))

    assert 'HEAD is in origin/main' in verdicts['ff']
    assert 'patch-id twin' in verdicts['pick']
    assert verdicts['squash']
    wrong = {name: verdicts[name] for name in ('open', 'reverted', 'indent') if verdicts[name] is not None}
    # reverted: main cherry-picked it and reverted it again; indent: main's twin differs only in indentation.
    assert not wrong
    assert file_snapshot(origin_repo) == before


def test_reclaim_lists_then_removes_only_what_cannot_be_lost(origin_repo, tmp_path, capsys, monkeypatch):
    tmp_path = tmp_path.resolve()
    qa = tmp_path / 'qa'
    runs_tmp = write(qa / 'a633-video' / 'runs' / 'tmp' / 'blob.bin').parent
    trees = add_worktrees(origin_repo, tmp_path, qa)
    clones_tmp = write(qa / 'a633-video' / 'clones' / 'tmp' / 'blob.bin').parent
    clone_work = write(clones_tmp / 'clone' / 'work.py')
    write(clones_tmp / 'clone' / '.git' / 'HEAD', 'ref: refs/heads/main\n')
    source = write(qa / 'ui-568' / 'run1' / 'source' / 'app.py').parent
    write(source / '.GIT' / 'HEAD', 'ref: refs/heads/main\n')
    mirror_tmp = write(qa / 'a633-video' / 'mirror' / 'tmp' / 'blob.bin').parent
    run_git(mirror_tmp, 'init', '-q', '--bare', 'backup.git')
    plain_tmp = write(qa / 'review-569' / 'tmp' / 'blob.bin').parent
    backdate(qa)
    recent_tmp = write(qa / 'review-569' / 'later' / 'tmp' / 'new.bin').parent
    receipt = tmp_path / 'receipt.jsonl'
    precious = run_git(trees['merged'], 'rev-parse', 'HEAD@{1}').strip()
    expected = {
        trees['merged']: ('RECLAIM', 'origin/main); clean; 1 commit(s) only in its reflog, backed up'),
        trees['flagged']: ('KEEP', '2 file(s) marked skip-worktree or assume-unchanged: base.txt, ff.txt'),
        trees['marked']: ('KEEP', '3 per-worktree ref(s): refs/bisect/bad, refs/rewritten/onto, refs/worktree/keep'),
        trees['secrets']: ('KEEP', '4 ignored path(s) not known to be rebuildable: .env, API/.env, data/ …'),
        trees['untracked']: ('KEEP', '1 uncommitted change(s)'),
        trees['nested']: ('KEEP', '1 uncommitted change(s)'),
        trees['fresh']: ('KEEP', 'clean, but touched 0.0 h ago'),
        runs_tmp: ('KEEP', 'wt-nested'),
        clones_tmp: ('KEEP', 'clone'),
        source: ('KEEP', 'holds 1 checkout(s)'),
        mirror_tmp: ('KEEP', 'backup.git'),
        plain_tmp: ('RECLAIM', '#569 closed'),
        recent_tmp: ('KEEP', 'last hour'),
    }
    before = file_snapshot(tmp_path)
    # --apply below works from this listing's plan, kept here.
    plans = {}

    def keep_plan(name, real):
        def planned(*args):
            if name not in plans:
                plans[name] = real(*args)
            return plans[name]
        return planned

    for name in ('worktree_items', 'qa_items'):
        monkeypatch.setattr(qa_reclaim, name, keep_plan(name, getattr(qa_reclaim, name)))

    rc, out, _ = reclaim(capsys, '--repo', str(trees['repo']), '--qa-root', str(qa))

    assert rc == 0 and 'list only' in out
    assert file_snapshot(tmp_path) == before
    lines = {path: line_for(out, path) for path in expected}
    wrong = [f'listed {lines[path]}' for path, (verdict, why) in expected.items()
             if not (lines[path].startswith(verdict) and why in lines[path])]

    # The plan goes stale between listing and removing: --apply has to judge each item again, with the
    # tree's HEAD and the time of the removal. wt-fresh is held by the 24 h window alone; wt-merged gets a
    # commit after the listing, which only its new HEAD reaches.
    for item in [*plans['worktree_items'], *plans['qa_items'][0]]:
        item.reclaim = item.reclaim or item.path in (trees['marked'], trees['fresh'], recent_tmp)
    run_git(trees['merged'], 'commit', '-q', '--allow-empty', '-m', 'late')
    late = run_git(trees['merged'], 'rev-parse', 'HEAD').strip()
    backdate_worktree(trees['merged'])
    rc, out, _ = reclaim(capsys, '--repo', str(trees['repo']), '--qa-root', str(qa), '--apply', '--receipt', str(receipt))

    assert rc == 0, out
    listed = run_git(trees['repo'], 'worktree', 'list', '--porcelain').replace('\\', '/')
    survivors = [trees[name] / file for name, file in (('secrets', '.env'), ('secrets', 'API/.env'),
                 ('secrets', 'data/projects.json'), ('untracked', 'notes.txt'),
                 ('nested', 'base.txt'), ('fresh', 'base.txt'), ('flagged', 'ff.txt'), ('flagged', 'base.txt'))]
    survivors += [clone_work, clones_tmp / 'clone' / '.git' / 'HEAD', source / 'app.py', source / '.GIT' / 'HEAD',
                  mirror_tmp / 'backup.git' / 'HEAD', recent_tmp / 'new.bin']
    wrong += [f'deleted {path}' for path in survivors if not path.is_file()]
    wrong += [f'unregistered {trees[name]}' for name in WORKTREES
              if name != 'merged' and trees[name].as_posix() not in listed]
    records = receipt_records(receipt)
    results = {}
    for record in records:
        results.setdefault(record['path'], []).append(record.get('result'))
    if results != {str(trees['merged']): ['started', 'removed'], str(plain_tmp): ['started', 'removed'],
                   str(trees['marked']): ['skipped'], str(trees['fresh']): ['skipped'], str(recent_tmp): ['skipped']}:
        wrong.append('receipt ' + '; '.join(f'{path} {steps}' for path, steps in results.items()))
    wrong += [f'receipt reason {record["reason"]}' for record in records
              if record['path'] in (str(plain_tmp), str(recent_tmp)) and not record['reason'].startswith('#569 closed')]
    wrong += [f'receipt reason {record["reason"]}' for record in records
              if record['path'] == str(trees['marked']) and 'per-worktree ref' not in record['reason']]
    reflog_ref = f'refs/qa-reclaimed-reflog/wt-merged/{precious[:12]}'
    backups = dict(row.split() for row in run_git(trees['repo'], 'for-each-ref', '--format=%(refname) %(objectname)',
                                                  'refs/qa-reclaimed/', 'refs/qa-reclaimed-reflog/').splitlines())
    if backups != {'refs/qa-reclaimed/wt-merged': late, reflog_ref: precious}:
        wrong.append(f'backup refs {backups}')
    assert not wrong, '\n'.join(wrong).replace(str(tmp_path), '<tmp>')
    assert (trees['secrets'] / '.env').read_text(encoding='utf-8') == 'mine\n'
    assert not trees['merged'].exists() and trees['merged'].as_posix() not in listed and not plain_tmp.exists()
    removed = [record for record in records if record['path'] == str(trees['merged'])]
    assert all(record['head'] == late and record['backup_ref'] == 'refs/qa-reclaimed/wt-merged'
               and record['reflog_refs'] == [reflog_ref] and record['reflog_backups'] == 1 for record in removed)
    assert all(record['time'] and record['reason'] for record in records)


def test_interrupted_removal_is_visible_in_the_receipt(origin_repo, tmp_path, monkeypatch):
    tmp_path = tmp_path.resolve()
    blob = write(tmp_path / 'qa' / 'review-569' / 'tmp' / 'blob.bin')
    backdate(tmp_path / 'qa')
    receipt = tmp_path / 'receipt.jsonl'
    real = qa_reclaim.sweep

    def interrupted(path, apply):
        if apply:
            raise KeyboardInterrupt
        return real(path, apply)

    monkeypatch.setattr(qa_reclaim, 'sweep', interrupted)
    with pytest.raises(KeyboardInterrupt):
        qa_reclaim._qa_reclaim_main(['--repo', str(origin_repo), '--no-worktrees', '--qa-root', str(tmp_path / 'qa'),
                                     '--apply', '--receipt', str(receipt)], tickets=lookup_from(tickets_opened_long_ago()))

    assert [(record['path'], record['result']) for record in receipt_records(receipt)] == [(str(blob.parent), 'started')]
    assert blob.is_file()


class FakeGit:
    """Answers each git command by the first matching argument prefix; anything else is a test error."""

    def __init__(self, answers: dict[tuple[str, ...], tuple[int, str]]):
        self.answers, self.calls = answers, []

    def run(self, *args, cwd=None, env=None, stdin=None) -> subprocess.CompletedProcess:
        self.calls.append(args)
        for prefix, (rc, out) in self.answers.items():
            if args[:len(prefix)] == prefix:
                return subprocess.CompletedProcess(args, rc, out, 'fake failure' if rc else '')
        raise AssertionError(f'unexpected git {args}')

    def out(self, *args, cwd=None) -> str:
        return qa_reclaim.Git.out(self, *args, cwd=cwd)


HEAD, PINNED, UNPINNED = 'a' * 40, 'b' * 40, 'c' * 40


# Without its HEAD ref a squashed or rebased tree's HEAD is reachable from that tree alone.
@pytest.mark.parametrize(('failing', 'made'), [
    ([f'refs/qa-reclaimed-reflog/wt/{UNPINNED[:12]}'], ('refs/qa-reclaimed/wt', [f'refs/qa-reclaimed-reflog/wt/{PINNED[:12]}'])),
    (['refs/qa-reclaimed/wt', f'refs/qa-reclaimed/wt-{HEAD[:12]}'], (None, [])),
], ids=['reflog-ref', 'head-ref'])
def test_a_failed_backup_keeps_the_tree_and_names_the_refs_already_made(tmp_path, failing, made):
    git = FakeGit({**{('update-ref', ref): (1, '') for ref in failing}, ('update-ref',): (0, ''),
                   ('rev-parse',): (1, ''), ('worktree', 'remove'): (0, '')})
    item = qa_reclaim.Item('worktree', tmp_path / 'wt', 'merged; clean', True, 1, head=HEAD, reflog=(PINNED, UNPINNED))
    receipt = tmp_path / 'receipt.jsonl'

    assert not qa_reclaim._apply(git, [item], receipt)

    assert not [call for call in git.calls if call[:2] == ('worktree', 'remove')]
    [record] = receipt_records(receipt)
    assert (record['result'], record['backup_ref'], record['reflog_refs'], record['reflog_backups']) == (
        'failed', *made, len(made[1]))
    assert 'fake failure' in record['error']


def test_a_tree_whose_reflog_cannot_be_read_is_kept(tmp_path):
    head = 'a' * 40
    git = FakeGit({('status',): (0, ''), ('ls-files',): (0, ''), ('for-each-ref',): (0, ''),
                   ('log', '-g'): (0, f'{head}\n{"b" * 40}\n'), ('rev-list',): (1, '')})
    line = types.SimpleNamespace(name='origin/main', merged_reason=lambda sha: 'merging it into origin/main changes nothing')
    tree = tmp_path / 'wt'
    tree.mkdir()

    # Judged two days on: the tree was only made now.
    item = qa_reclaim.worktree_verdict(git, line, tmp_path / 'elsewhere', {'path': tree, 'HEAD': head},
                                       time.time() + 2 * qa_reclaim.WORKTREE_IDLE)

    assert not item.reclaim and 'its reflog could not be read: git rev-list: fake failure' in item.reason


def test_list_only_leaves_qa_dirs_alone_and_sizes_each_candidate(origin_repo, shared_qa, capsys):
    qa = shared_qa
    before = file_snapshot(qa['qa'])

    rc, out, asked = reclaim(capsys, '--repo', str(origin_repo), '--no-worktrees', '--qa-root', str(qa['qa']),
                             '--verbose')

    assert rc == 0
    assert file_snapshot(qa['qa']) == before
    for path in (qa['tmp_blob'].parent, qa['source_file'].parent, qa['tar'], qa['env_file'].parent,
                 qa['dead_blob'].parents[1]):
        line = line_for(out, path)
        assert line.startswith('RECLAIM') and 'MiB' in line, line
    assert f'keeps {len(EVIDENCE)} protected' in line_for(out, qa['tmp_blob'].parent)
    assert line_for(out, qa['live_blob'].parents[1]).startswith('KEEP')
    assert line_for(out, qa['recent_tmp'].parent).startswith('KEEP')
    assert '#570 open' in line_for(out, qa['qa'] / 'review-570')
    assert '#417 open' in line_for(out, qa['qa'] / '378-417-design')
    assert '#999 unknown' in line_for(out, qa['qa'] / 'review-999')
    for name in ('review-645b', 'review-0105', 'notes'):
        assert line_for(out, qa['qa'] / name).startswith('SKIP')
    assert str(qa['checkout_tmp'].parent) not in out
    assert asked == {633, 568, 569, 570, 378, 417, 999}
    assert 'reclaimable qa: 5 item(s)' in out
    assert not list(qa['qa'].rglob('*receipt*'))


def test_qa_dir_created_before_its_ticket_was_opened_is_not_that_tickets(origin_repo, shared_qa, capsys):
    qa = shared_qa
    tickets = tickets_opened_long_ago()
    tickets[633] = qa_reclaim.Ticket('CLOSED', born(qa['qa'] / 'a633-video') + 86400)
    tickets[568] = qa_reclaim.Ticket('CLOSED', born(qa['qa'] / 'ui-568') - 1)

    rc, out, _ = reclaim(capsys, '--repo', str(origin_repo), '--no-worktrees', '--qa-root', str(qa['qa']),
                         tickets=tickets)

    assert rc == 0
    line = line_for(out, qa['qa'] / 'a633-video')
    assert line.startswith('SKIP') and 'before #633 was opened' in line, line
    assert str(qa['qa'] / 'a633-video') + os.sep not in out
    assert line_for(out, qa['source_file'].parent).startswith('RECLAIM')
    assert line_for(out, qa['tar']).startswith('RECLAIM')


def test_qa_dir_without_a_creation_time_is_skipped(origin_repo, shared_qa, capsys, monkeypatch):
    qa = shared_qa
    real = qa_reclaim.dir_created
    monkeypatch.setattr(qa_reclaim, 'dir_created', lambda path: None if path.name == 'review-569' else real(path))

    rc, out, _ = reclaim(capsys, '--repo', str(origin_repo), '--no-worktrees', '--qa-root', str(qa['qa']))

    assert rc == 0
    line = line_for(out, qa['qa'] / 'review-569')
    assert line.startswith('SKIP') and 'creation time' in line, line
    assert str(qa['env_file'].parent) not in out and str(qa['dead_blob'].parents[1]) not in out
    assert line_for(out, qa['tmp_blob'].parent).startswith('RECLAIM')


def test_creation_time_comes_from_birth_time_never_from_mtime():
    windows_stat = types.SimpleNamespace(st_birthtime=100.0, st_ctime=200.0, st_mtime=300.0)
    older_windows_stat = types.SimpleNamespace(st_ctime=200.0, st_mtime=300.0)
    linux_stat = types.SimpleNamespace(st_ctime=200.0, st_mtime=300.0)
    assert qa_reclaim.birth_time(windows_stat, windows=True) == 100.0
    assert qa_reclaim.birth_time(older_windows_stat, windows=True) == 200.0
    assert qa_reclaim.birth_time(linux_stat, windows=False) is None


def test_gh_lookup_takes_state_and_creation_from_one_issue_list(monkeypatch, tmp_path):
    calls = []
    rows = [{'number': 633, 'state': 'CLOSED', 'createdAt': '2026-12-04T05:40:25Z'},
            {'number': 700, 'state': 'OPEN', 'createdAt': '2026-12-08T00:00:00Z'}]

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, json.dumps(rows), '')

    monkeypatch.setattr(qa_reclaim.subprocess, 'run', fake_run)
    found = qa_reclaim.gh_tickets(tmp_path)({633, 999})

    assert len(calls) == 1 and calls[0][:3] == ['gh', 'issue', 'list']
    assert set(calls[0][calls[0].index('--json') + 1].split(',')) >= {'number', 'state', 'createdAt'}
    opened = datetime(2026, 12, 4, 5, 40, 25, tzinfo=timezone.utc).timestamp()
    assert found == {633: qa_reclaim.Ticket('CLOSED', opened)}


def test_apply_removes_rebuildable_files_and_keeps_every_piece_of_evidence(origin_repo, tmp_path, capsys):
    tmp_path = tmp_path.resolve()
    qa = build_qa(tmp_path)
    receipt = tmp_path / 'receipt.jsonl'
    untouched = [qa[key] for key in ('top_delivery', 'top_log', 'run_json', 'live_blob', 'open_tmp', 'half_open_tmp',
                                     'unknown_tmp', 'unrecognized_tmp', 'date_tmp', 'unnamed_tmp', 'checkout_tmp',
                                     'recent_tmp')]

    rc, out, _ = reclaim(capsys, '--repo', str(origin_repo), '--no-worktrees', '--qa-root', str(qa['qa']),
                         '--apply', '--receipt', str(receipt))

    assert rc == 0, out
    for key in ('tmp_blob', 'tmp_deep', 'source_file', 'tar', 'env_file', 'dead_blob'):
        assert not qa[key].exists(), key
    assert not qa['env_file'].parent.exists()
    assert [path for path in [*qa['evidence'], *untouched] if not path.is_file()] == []
    records = receipt_records(receipt)
    removed = [record for record in records if record['result'] == 'removed']
    assert {Path(record['path']) for record in removed} == {
        qa['tmp_blob'].parent, qa['source_file'].parent, qa['tar'], qa['env_file'].parent, qa['dead_blob'].parents[1]}
    assert [record['result'] for record in records] == ['started', 'removed'] * len(removed)
    assert all(record['bytes'] > 0 and record['reason'] and record['time'] for record in removed)


def test_ticket_lookup_failure_changes_nothing(origin_repo, tmp_path, capsys):
    tmp_path = tmp_path.resolve()
    qa = build_qa(tmp_path)
    before = file_snapshot(qa['qa'])

    def broken(numbers):
        raise RuntimeError('gh issue list: offline')

    rc = qa_reclaim._qa_reclaim_main(['--repo', str(origin_repo), '--no-worktrees', '--qa-root', str(qa['qa']),
                                      '--apply', '--receipt', str(tmp_path / 'receipt.jsonl')], tickets=broken)

    assert rc == 2
    assert 'offline' in capsys.readouterr().err
    assert file_snapshot(qa['qa']) == before
    assert not (tmp_path / 'receipt.jsonl').exists()
