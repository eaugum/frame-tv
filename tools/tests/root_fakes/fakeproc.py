"""Shared by the root harness (tools/tests/roottv.py) and the fake tv.py: the sandbox every run goes into, and a kill
that leaves nothing behind.

sandbox_argv(writable): what to put in front of a command so it can write only inside `writable` (and /dev), has no
network and can't read the owner's tools/root/work/, root.local.env or config.properties. macOS only (sandbox-exec);
anywhere else it refuses, except on GitHub Actions, where it warns and runs the command uncontained. macOS refuses a
second, different sandbox inside one (sandbox_apply: Operation not permitted), so there is one layer: the harness puts
each run in one, and the fake tv.py puts itself in one only when started outside (sandboxed()).

stop_and_kill(proc): stops proc and every process below it or in a process group one of them is in (the fake tv.py
starts TV scripts in a session of their own), then kills them all, and repeats until none is left. Stopping first is
what makes it a clean cut: a process that is stopped can't start another, and a parent whose child dies doesn't run on.

watch(proc, flag, deadline): waits for proc; when it ends, when `flag` appears or at the deadline it stops and kills
what is left of the run too (e.g. "( sleep 2; mkdir x ) &" from a script that has ended), then reaps proc.
"""
import ctypes
import os
import signal
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SANDBOX_EXEC = '/usr/bin/sandbox-exec'


class Uncontained(Exception):
    """No way to contain the TV scripts here."""


def _main_checkout(repo):
    """The main checkout when repo is a git worktree (its .git is a file pointing into the main .git), else repo."""
    git = os.path.join(repo, '.git')
    if os.path.isfile(git):
        with open(git) as f:
            line = f.read().strip()
        if line.startswith('gitdir: ') and '/.git/worktrees/' in line:
            return line[len('gitdir: '):].split('/.git/worktrees/')[0]
    return repo


def secret_paths():
    """What no run may read: the owner's root work folder, TV settings and app settings, here and in the main
    checkout."""
    repo = os.path.realpath(os.path.join(HERE, '..', '..', '..'))
    out = []
    for r in sorted({repo, os.path.realpath(_main_checkout(repo))}):
        out += [('subpath', os.path.join(r, 'tools', 'root', 'work')),
                ('literal', os.path.join(r, 'tools', 'root', 'root.local.env')),
                ('literal', os.path.join(r, 'config.properties'))]
    return out


def _quote(path):
    if '"' in path or '\\' in path or not path.startswith('/'):
        raise Uncontained('path not usable in a sandbox profile: %r' % path)
    return '"%s"' % path


def profile(writable):
    writes = ' '.join('(subpath %s)' % _quote(os.path.realpath(w)) for w in writable)
    reads = ' '.join('(%s %s)' % (kind, _quote(p)) for kind, p in secret_paths())
    return ('(version 1)\n(allow default)\n(deny network*)\n(deny file-write* (subpath "/"))\n'
            '(allow file-write* %s (subpath "/dev"))\n(deny file-read* %s)\n' % (writes, reads))


def sandboxed():
    """Whether this process already runs in a sandbox (macOS)."""
    if sys.platform != 'darwin':
        return False
    lib = ctypes.CDLL('/usr/lib/system/libsystem_sandbox.dylib')
    lib.sandbox_check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    return lib.sandbox_check(os.getpid(), None, 0) != 0


_warned = []


def sandbox_argv(writable, platform=None, environ=None, exe=SANDBOX_EXEC):
    platform = sys.platform if platform is None else platform
    environ = os.environ if environ is None else environ
    if not writable:
        raise Uncontained('a sandbox needs at least one writable folder')
    if platform == 'darwin':
        if not os.access(exe, os.X_OK):
            raise Uncontained('%s is missing: the root harness never runs TV scripts uncontained on macOS' % exe)
        return [exe, '-p', profile(writable)]
    if environ.get('GITHUB_ACTIONS') == 'true':
        if not _warned:
            _warned.append(1)
            print('\n%s\nWARNING: root harness on %s without a sandbox (GitHub Actions only): the TV scripts and '
                  'root.sh run UNCONTAINED.\n%s' % ('!' * 78, platform, '!' * 78), file=sys.stderr)
        return []
    raise Uncontained('no sandbox on %s: the root harness runs only on macOS (sandbox-exec), or uncontained on '
                      'GitHub Actions' % platform)


# The process table: {pid: (ppid, pgid, state, start)}, state 'Z' for a zombie. start tells a reused pid apart.

class _BsdInfo(ctypes.Structure):
    _fields_ = [('flags', ctypes.c_uint32), ('status', ctypes.c_uint32), ('xstatus', ctypes.c_uint32),
                ('pid', ctypes.c_uint32), ('ppid', ctypes.c_uint32), ('ids', ctypes.c_uint32 * 6),
                ('rfu', ctypes.c_uint32), ('comm', ctypes.c_char * 16), ('name', ctypes.c_char * 32),
                ('nfiles', ctypes.c_uint32), ('pgid', ctypes.c_uint32), ('pjobc', ctypes.c_uint32),
                ('tdev', ctypes.c_uint32), ('tpgid', ctypes.c_uint32), ('nice', ctypes.c_int32),
                ('start_sec', ctypes.c_uint64), ('start_usec', ctypes.c_uint64)]


_libproc = []


def _darwin_processes():
    if not _libproc:
        _libproc.append(ctypes.CDLL('/usr/lib/libproc.dylib', use_errno=True))
    lib = _libproc[0]
    n = lib.proc_listallpids(None, 0)
    pids = (ctypes.c_int * (n + 256))()
    n = lib.proc_listallpids(pids, ctypes.sizeof(pids))
    out, info = {}, _BsdInfo()
    for pid in pids[:n]:
        if pid > 0 and lib.proc_pidinfo(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info)) == ctypes.sizeof(info):
            out[pid] = (info.ppid, info.pgid, 'Z' if info.status == 5 else 'T' if info.status == 4 else 'R',
                        (info.start_sec, info.start_usec))
    return out


def _proc_processes():
    out = {}
    for name in os.listdir('/proc'):
        if name.isdigit():
            try:
                with open('/proc/%s/stat' % name) as f:
                    fields = f.read().rsplit(')', 1)[1].split()
            except OSError:
                continue
            out[int(name)] = (int(fields[1]), int(fields[2]), fields[0], fields[19])
    return out


def processes():
    return _darwin_processes() if sys.platform == 'darwin' else _proc_processes()


def _signal(pid, sig, table, known):
    """sig to pid, only while it is still the process we saw (same start)."""
    if pid <= 1 or pid == os.getpid() or pid not in table or table[pid][3] != known.get(pid, table[pid][3]):
        return
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _family(leader, table, groups):
    """leader, everything below it, and everything in a group one of them is in."""
    mine = os.getpgrp()
    out, grew = {leader}, True
    while grew:
        groups |= {table[p][1] for p in out if p in table} - {0, 1, mine}
        more = {p for p, row in table.items() if row[0] in out or row[1] in groups} - out - {os.getpid()}
        out |= more
        grew = bool(more)
    return out


def watch(proc, flag, deadline):
    """('exit', code), ('flag', code) or ('timeout', code), with nothing of the run left running."""
    pause = 0.001
    while True:
        # Ended, but not reaped: its pid, and so its process group, stay ours until stop_and_kill reaps it.
        if os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
            return 'exit', stop_and_kill(proc)
        if os.path.lexists(flag):
            return 'flag', stop_and_kill(proc)
        if time.monotonic() > deadline:
            return 'timeout', stop_and_kill(proc)
        time.sleep(pause)
        pause = min(pause * 2, 0.05)


def stop_and_kill(proc, patience=10):
    """Stop proc (a subprocess.Popen started in a session of its own, not reaped yet) and everything that belongs to
    it, kill them, and wait until they are gone. Reaps proc. AssertionError if something survives `patience` s."""
    known, groups, quiet = {}, {proc.pid}, 0
    while quiet < 2:   # two looks in a row without anything new: everything is stopped
        table = processes()
        new = [p for p in _family(proc.pid, table, groups) if p in table and known.get(p) != table[p][3]]
        for p in new:
            known[p] = table[p][3]
            _signal(p, signal.SIGSTOP, table, known)
        quiet = 0 if new else quiet + 1
    deadline = time.monotonic() + patience
    while True:
        table = processes()
        alive = [p for p in _family(proc.pid, table, groups) if p in table and table[p][2] != 'Z'
                 and known.get(p, table[p][3]) == table[p][3]]
        if not alive:
            break
        if time.monotonic() > deadline:
            raise AssertionError('processes still running after the kill: %s' % sorted(alive))
        for p in alive:
            known.setdefault(p, table[p][3])
            _signal(p, signal.SIGSTOP, table, known)
        for p in alive:
            _signal(p, signal.SIGKILL, table, known)
        time.sleep(0.005)
    return proc.wait()
