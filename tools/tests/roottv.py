"""The root harness: tools/root/ run on this Mac against a fake TV, with fakes for the TV's commands.

FakeTV runs a TV script (tools/root/tv/*.sh) the way root.sh's tvscript() sends it: frame.sh and the script in one
file, through `tv exec --script FILE --arg ...`, here the fake quiet-tizen tv.py in root_fakes/. FakeRootSh runs
tools/root/root.sh itself (prepare, check, status, apply, restore) from a copy of tools/root/, against the same fake TV.

The fake TV is a folder (self.root). The scripts' absolute TV paths (/opt/..., /proc/..., /home/owner/...,
/usr/bin/dotnet) are redirected into it by one sed script (redirect_sed below), which the fake tv.py applies to every
script and command before running it, and the fake systemctl to the unit files it shows: the scripts themselves are
not changed. The fake commands come first on PATH (root_fakes/: sqlite3, vconftool, systemctl, id, sleep, ls; nc,
arch, git, curl for root.sh; sdb, the Mac's dotnet and quiet-tizen's build.py in their work/ places; dotnet and
sha256sum at the fake TV's /usr/bin/), after one folder of commands a test plants (plant_on_path). sqlite3 is the real
one on real database files; the others keep their state under self.state. Each FakeTV has its own copy of
tools/root/tv/ (self.scripts), so a test can change the lists in frame.sh (set_list).

Containment: every run (tv.py, root.sh, sh()) goes through _run, inside sandbox-exec: it can write only to this fake
TV's own roottv-* folder(s) and /dev, has no network, and can't read the owner's tools/root/work/, root.local.env or
config.properties (root_fakes/fakeproc.py); started on its own, the fake tv.py puts itself in the same kind of
sandbox. macOS allows no second sandbox inside one, so the tests fail when started inside sandbox-exec. The fakes and
tv.py also refuse paths that lead out of the fake TV. Without sandbox-exec, or without sqlite3 or dash, the tests fail;
off macOS they run only on GitHub Actions, uncontained, with a warning.
Temporary folders are made with make_temp() and removed only through remove_temp(), which removes nothing else.

Every fake logs each call (self.calls()), and can be told to misbehave (self.fault(), rules in root_fakes/fakelib.sh):
fail, print nothing, print garbage, be killed, or do its work and then fail or be killed, for every call or only the
Nth that matches a pattern of its arguments. A kill stops everything the run started before it kills it, so nothing
runs after the call that asked for it.

Not modelled: the real Probe.dll and Samsung's app framework (set-home accepts any app id), the full pkgmgr schema,
the TV's own sqlite3 version, systemd beyond one unit per call, the real quiet-tizen tv.py's output and exit codes,
sdb itself, and timing (sleep returns at once).

A full apply or restore takes seconds (the scripts' many $(... | ...) take ~20 ms each on macOS), so start independent
scenarios side by side with background() and assert on their results.
"""
import collections
import concurrent.futures
import hashlib
import importlib.util
import os
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
FAKES = os.path.join(HERE, 'root_fakes')
TOOLS_ROOT = os.path.join(REPO, 'tools', 'root')
REAL_SQLITE3 = shutil.which('sqlite3')
DASH = shutil.which('dash')
SHELL_FAKES = ('sqlite3', 'vconftool', 'systemctl', 'id', 'sleep', 'ls',   # on PATH
               'nc', 'arch', 'curl', 'git')
TIMEOUT = 300   # seconds for one run; generous, so a loaded machine doesn't give false reds

_spec = importlib.util.spec_from_file_location('fakeproc', os.path.join(FAKES, 'fakeproc.py'))
fakeproc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fakeproc)

# The fake TV's own values before anything is changed. The three Home keys differ on purpose, so a value put back in
# the wrong place shows.
HOME_MAIN = 'sample.smarthub'
HOME_VALUES = {'db/appfw/home_appid': 'sample.smarthub', 'db/appfw/startup_appid': 'sample.startup',
               'db/appfw/booting_appid_backup': 'sample.booting'}
PREF_ON = {'bool': '1', 'string': 'true'}
OTHER_APPS = ('sample.kept-app', 'sample.another-kept-app')
# frame.sh's lists: one item per line, or words on one line.
LISTS = {'APPS': 'lines', 'PREFS': 'lines', 'STOPS': 'lines', 'MASKS': 'words', 'HOME_KEYS': 'words'}

Result = collections.namedtuple('Result', 'code out err')
Result.output = property(lambda r: r.out + r.err)

_pool = concurrent.futures.ThreadPoolExecutor(max_workers=8)


def background(fn, *args, **kwargs):
    """fn(*args) in a thread; .result() gives its return value or raises what it raised."""
    return _pool.submit(fn, *args, **kwargs)


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)
    if mode is not None:
        os.chmod(path, mode)


def example_build():
    """TV_BUILD in root.example.env: the build the fake TV is on unless a test says otherwise."""
    return re.search(r'(?m)^TV_BUILD=(\S+)$', read(os.path.join(TOOLS_ROOT, 'root.example.env'))).group(1)


def require_tools():
    """sqlite3, dash and a sandbox, or a loud failure (on GitHub Actions a skip for missing tools, and no sandbox)."""
    missing = [name for name, path in (('sqlite3', REAL_SQLITE3), ('dash', DASH)) if not path]
    if missing:
        message = 'the root harness needs %s on this machine' % ' and '.join(missing)
        if os.environ.get('GITHUB_ACTIONS') == 'true':
            raise unittest.SkipTest(message)
        raise AssertionError(message)
    if fakeproc.sandboxed():
        raise AssertionError('root harness: already inside a sandbox, and macOS allows no second one; run the tests '
                             'outside sandbox-exec (the harness puts every run in its own)')
    sandbox([tempfile.gettempdir()])


def sandbox(writable):
    try:
        return fakeproc.sandbox_argv(writable)
    except fakeproc.Uncontained as e:
        raise AssertionError('root harness: %s' % e)


# Temporary folders: made here, removed only here.

_made = set()
_made_lock = threading.Lock()


def make_temp(prefix='roottv-'):
    assert prefix.startswith('roottv-'), prefix
    path = os.path.realpath(tempfile.mkdtemp(prefix=prefix))
    with _made_lock:
        _made.add(path)
    return path


def remove_temp(path):
    """Remove a folder that make_temp() made in this process, and nothing else."""
    with _made_lock:
        ours = path in _made
    if (not ours or os.path.islink(path) or os.path.realpath(path) != path
            or os.path.dirname(path) != os.path.realpath(tempfile.gettempdir())
            or not os.path.basename(path).startswith('roottv-')):
        raise AssertionError('not a harness folder, left alone: %s' % path)
    try:
        shutil.rmtree(path)
    except OSError:
        time.sleep(0.2)   # a file that went away under rmtree; once more, and then it's an error
        shutil.rmtree(path)
    with _made_lock:
        _made.discard(path)


def leftovers():
    """Folders make_temp() made that are still there."""
    with _made_lock:
        return sorted(p for p in _made if os.path.lexists(p))


def frame_lists(path=os.path.join(TOOLS_ROOT, 'tv', 'frame.sh')):
    """The lists and names in frame.sh, so the fake TV follows them."""
    text = read(path)
    quoted = dict(re.findall(r"(?m)^([A-Z_]+)='([^']*)'", text))
    plain = dict(re.findall(r'(?m)^([A-Z_]+)=([^\s\'"$]+)$', text))
    rows = lambda name: [line.split() for line in quoted[name].strip().split('\n') if line.strip()]
    return {
        'apps': quoted['APPS'].split(),
        'prefs': [(k, t, off) for k, t, off in rows('PREFS')],
        'stops': [(u, m) for u, m in rows('STOPS')],
        'home_keys': quoted['HOME_KEYS'].split(),
        'masks': quoted['MASKS'].split(),
        'frame_tv': plain['FRAME_TV'],
        'state': plain['STATE'],
        'registry': plain['REGISTRY'],
        'was': plain['WAS'],
        'markers': plain['MARKERS'],
    }


def redirect_sed(root):
    """The one place TV paths are moved into the fake TV: /opt/, /proc/, /home/owner/, and the commands the scripts
    call by full path (dotnet, sha256sum, ls, id in /usr/bin or /bin) when they start a path (not inside another
    one)."""
    assert not re.search(r'[#&\\\s]', root), root
    # The second rule eats the character after a path, so it runs twice for two paths in a row ("/a/x /b/x").
    command = ('s#(^|[^A-Za-z0-9_./-])/((usr/)?bin/(dotnet|sha256sum|ls|id))([^A-Za-z0-9_./-]|$)'
               '#\\1%s/\\2\\5#g\n' % root)
    return 's#(^|[^A-Za-z0-9_./-])/(opt|proc|home/owner)/#\\1%s/\\2/#g\n' % root + command * 2


def _plain(name, what):
    """A name for a file under a harness folder: relative, with no '.', '..' or empty segments."""
    parts = name.split('/')
    if name.startswith('/') or any(p in ('', '.', '..') for p in parts):
        raise AssertionError('%s: not a plain relative name: %r' % (what, name))
    return name


def guarded(bases, path):
    """path, refused unless it is inside one of `bases` with no symlink anywhere below the base, the last name
    included. TV scripts and root.sh can write inside these folders, so a link one of them left there must not lead
    a helper, which runs outside the sandbox, anywhere else."""
    path = os.path.abspath(path)
    base = next((b for b in bases if path == b or path.startswith(b + '/')), None)
    if base is None:
        raise AssertionError('refusing %s: not inside the harness folders %s' % (path, bases))
    here = base
    for part in path[len(base):].split('/')[1:]:
        here = os.path.join(here, part)
        try:
            mode = os.lstat(here).st_mode
        except FileNotFoundError:
            break
        if stat.S_ISLNK(mode):
            raise AssertionError('refusing %s: %s is a symlink' % (path, here))
    return path


def sha256(data):
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


class FakeTV:
    """A fake TV in a temporary folder. shell: what runs the TV scripts (the TV has a POSIX sh). tv_scripts: the
    folder whose frame.sh and scripts are copied in (tools/root/tv/). vconftool prints as the tested Frame does
    ("value = False (Boolean)"); plain_vconf: the lower-case form instead ("value = 0 (bool)"), where bool_words makes
    bools True/False.

    Every file the helpers below touch goes through guarded() (the _read, _write, _remove... methods): a TV script
    could have left a symlink in the folder, and the helpers run outside the sandbox."""

    def __init__(self, shell='/bin/sh', tv_scripts=None, build=None, bool_words=False, _scripts_at=None,
                 plain_vconf=False):
        require_tools()
        self.shell = shell
        self.bool_words = bool_words
        self.plain_vconf = plain_vconf
        self.probe_sums = None   # what put_probe() put on the TV, for run() to send as root.sh does
        self.dir = make_temp()
        try:
            self._setup(tv_scripts, build, _scripts_at)
        except BaseException:
            remove_temp(self.dir)
            raise

    def _setup(self, tv_scripts, build, scripts_at):
        if scripts_at:
            self.scripts = scripts_at
        else:
            self.scripts = os.path.join(self.dir, 'tv-scripts')
            shutil.copytree(tv_scripts or os.path.join(TOOLS_ROOT, 'tv'), self.scripts)
        self.tv_scripts = self.scripts
        self.lists = frame_lists(self._p(os.path.join(self.scripts, 'frame.sh')))
        self.root = os.path.join(self.dir, 'tv')
        self.state = os.path.join(self.dir, 'fake')
        # The fakes run from root_fakes/ itself: macOS checks every new executable on its first run, which a fresh
        # copy per test would pay for each time.
        self.bin = FAKES
        for name in SHELL_FAKES + ('dotnet', 'sdb', 'mac-dotnet', 'sha256sum'):
            assert os.access(os.path.join(FAKES, name), os.X_OK), 'root_fakes/%s must be executable' % name
        self._mkdirs(self.state)
        self._mkdirs(self.tv_path('/usr/bin'))
        os.symlink(os.path.join(FAKES, 'dotnet'), self._p(self.tv_path('/usr/bin/dotnet')))
        self.set_sha256sum('/usr/bin/sha256sum')
        self.set_tool('ls', '/bin/ls')
        self.set_tool('id', '/usr/bin/id')
        self._mkdirs(os.path.join(self.dir, 'planted'))
        self._write(os.path.join(self.state, 'redirect.sed'), redirect_sed(self.root))
        self._write(os.path.join(self.state, 'calls.log'), '')
        self._write(self.tv_path('/proc/uptime'), '12345.67 45678.90\n')
        self.set_tv_build(build or example_build())
        self._mkdirs(self.tv_path(self.lists['markers']))
        self._make_registry()
        self._make_was()
        for key, type_, _ in self.lists['prefs']:
            self.set_pref(key, PREF_ON[type_], type_)
        for key, value in HOME_VALUES.items():
            self.set_pref(key, value, 'string')
        self._write(os.path.join(self.state, 'home'), HOME_MAIN + '\n')
        for unit, marker in self.lists['stops']:
            self.set_unit(unit, 'active', 'enabled',
                          '[Unit]\nDescription=%s\nConditionPathExists=!%s/%s\n\n[Service]\nExecStart=/usr/bin/%s\n'
                          % (unit, self.lists['markers'], marker, marker))
        for unit in self.lists['masks']:
            self.set_unit(unit, 'active', 'enabled', '[Unit]\nDescription=%s\n\n[Service]\nExecStart=/usr/bin/x\n'
                          % unit)

    def cleanup(self):
        remove_temp(self.dir)

    # Files in the harness folders, never through a symlink

    def _p(self, path):
        return guarded(self.writable(), path)

    def _exists(self, path):
        return os.path.lexists(self._p(path))

    def _isdir(self, path):
        path = self._p(path)
        return os.path.lexists(path) and stat.S_ISDIR(os.lstat(path).st_mode)

    def _listdir(self, path):
        return sorted(os.listdir(self._p(path))) if self._isdir(path) else []

    def _mkdirs(self, path):
        path = self._p(path)
        if not os.path.lexists(path):
            self._mkdirs(os.path.dirname(path))
            os.mkdir(path)
        elif not stat.S_ISDIR(os.lstat(path).st_mode):
            raise AssertionError('refusing %s: not a folder' % path)

    def _read_bytes(self, path):
        fd = os.open(self._p(path), os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as f:
            return f.read()

    def _read(self, path):
        return self._read_bytes(path).decode('utf-8')

    def _write(self, path, text, mode=None, append=False):
        path = self._p(path)
        self._mkdirs(os.path.dirname(path))
        flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | (os.O_APPEND if append else os.O_TRUNC)
        fd = os.open(path, flags, 0o644)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            if mode is not None:
                os.fchmod(fd, mode)
            f.write(text)

    def _chmod(self, path, mode):
        os.chmod(self._p(path), mode)   # guarded(): not a link

    def _remove(self, path):
        os.unlink(self._p(path))

    def _rmtree(self, path):
        if self._isdir(path):
            assert shutil.rmtree.avoids_symlink_attacks, 'this Python rmtree follows links'
            shutil.rmtree(self._p(path))

    # Paths and environment

    def tv_path(self, path):
        """Where a TV path is in the fake TV."""
        assert path.startswith('/'), path
        _plain(path[1:], 'TV path')
        return self.root + path

    def env(self, **extra):
        env = {'PATH': os.pathsep.join([os.path.join(self.dir, 'planted'), self.bin, os.path.dirname(sys.executable),
                                        '/usr/bin', '/bin', '/usr/sbin', '/sbin']),
               'HOME': self.dir, 'TMPDIR': self.dir, 'LC_ALL': 'C', 'PYTHONUNBUFFERED': '1',
               'PYTHONDONTWRITEBYTECODE': '1', 'FAKE_ROOT': self.root, 'FAKE_STATE': self.state,
               'FAKE_BIN': self.bin, 'FAKE_SQLITE3': REAL_SQLITE3, 'FAKE_TV_SH': self.shell,
               'FAKE_TV_SCRIPTS': self.scripts, 'FAKE_TV_IP': '127.0.0.1', 'FAKE_WRITABLE': ':'.join(self.writable())}
        if self.bool_words:
            env['FAKE_VCONF_BOOLS'] = 'words'
        if self.plain_vconf:
            env['FAKE_VCONF_FORMAT'] = 'plain'
        env.update(extra)
        return env

    def writable(self):
        """The folders a run may write to."""
        return [self.dir]

    def _run(self, argv, cwd=None, timeout=TIMEOUT, env=None):
        """argv in the sandbox, in a session of its own. When it ends, a `kill` fault on the Mac side (root.sh's) asks
        for it, or the timeout comes, it and everything it started are stopped and killed, the TV script's session
        too, so nothing of the run outlives it."""
        flag = os.path.join(self.state, 'kill.root-sh')
        with tempfile.TemporaryFile('w+', dir=self.dir) as out, tempfile.TemporaryFile('w+', dir=self.dir) as err:
            p = subprocess.Popen(sandbox(self.writable()) + list(argv), cwd=cwd or self.dir, env=env or self.env(),
                                 stdout=out, stderr=err, text=True, start_new_session=True)
            self._p(flag)   # a link there would be followed by the check in watch()
            why, code = fakeproc.watch(p, flag, time.monotonic() + timeout)
            if why == 'flag':
                self._remove(flag)
            if why == 'timeout':
                raise AssertionError('%s timed out after %g s; it and everything it started were killed'
                                     % (' '.join(argv), timeout))
            out.seek(0)
            err.seek(0)
            return Result(code, out.read(), err.read())

    # Running things on the fake TV

    def probe_header(self):
        """The lines root.sh's tvscript() puts in front of frame.sh: the sha256 of Probe.dll and its runtimeconfig
        as built, here as put_probe() last put them on the TV (none before that)."""
        if not self.probe_sums:
            return ''
        return 'PROBE_DLL_SHA256=%s\nPROBE_CONFIG_SHA256=%s\n' % self.probe_sums

    def run(self, script, *args):
        """A TV script as tvscript() sends it: the Probe checksums (probe_header), frame.sh and the script in one
        file, then tv exec --script FILE --arg ..."""
        text = (self.probe_header() + self._read(os.path.join(self.scripts, 'frame.sh'))
                + self._read(os.path.join(self.scripts, script)))
        fd, path = tempfile.mkstemp(prefix='tv-', dir=self.dir)
        with os.fdopen(fd, 'w') as f:
            f.write(text)
        argv = ['exec', '--script', path]
        for a in args:
            argv += ['--arg', a]
        try:
            return self.tv(*argv)
        finally:
            self._remove(path)

    def tv(self, *args, timeout=TIMEOUT):
        """The fake quiet-tizen tv.py, as root.sh's tv() calls it."""
        return self._run([sys.executable, os.path.join(self.bin, 'tv.py'), '--host', '127.0.0.1'] + list(args),
                         timeout=timeout)

    def sh(self, command, cwd=None, **env):
        """A shell command with the fakes on PATH, in the same sandbox: for calling a fake directly."""
        return self._run(['/bin/sh', '-c', command], cwd=cwd, env=self.env(**env))

    def put_probe(self, content='fake Probe\n', config='{}\n', mode=0o600):
        """Probe.dll and its runtimeconfig where root.sh's probe_on_tv puts them, with `mode`; run() then sends
        their checksums."""
        for name, text in (('Probe.dll', content), ('Probe.runtimeconfig.json', config)):
            self._write(self.tv_path(self.lists['state'] + '/' + name), text, mode)
        self._chmod(self.tv_path(self.lists['state']), 0o700)
        self.probe_sums = (sha256(content), sha256(config))

    def probe_file(self, name='Probe.dll'):
        """(content, mode) of a file in the root scripts' folder on the fake TV, or None."""
        path = self.tv_path(self.lists['state'] + '/' + _plain(name, 'state file'))
        if not self._exists(path):
            return None
        return self._read(path), stat.S_IMODE(os.lstat(path).st_mode)

    def set_probe_file(self, name, content):
        """Changes a file in the root scripts' folder after the fact, as something else on the TV would."""
        path = self.tv_path(self.lists['state'] + '/' + _plain(name, 'state file'))
        self._write(path, content, stat.S_IMODE(os.lstat(self._p(path)).st_mode))

    def set_tool(self, name, at):
        """The TV's `name` (the fake in root_fakes/) only at `at`, /usr/bin/NAME or /bin/NAME, or None for none."""
        assert name in ('sha256sum', 'ls', 'id') and at in ('/usr/bin/' + name, '/bin/' + name, None), (name, at)
        for folder in ('/usr/bin', '/bin'):
            self._mkdirs(self.tv_path(folder))
            link = os.path.join(self._p(self.tv_path(folder)), name)   # unlinked, never followed
            if os.path.lexists(link):
                os.unlink(link)
        if at:
            os.symlink(os.path.join(FAKES, name), os.path.join(self._p(self.tv_path(os.path.dirname(at))), name))

    def set_sha256sum(self, at):
        """The TV's sha256sum only at `at`: /usr/bin/sha256sum, /bin/sha256sum, or None for none."""
        self.set_tool('sha256sum', at)

    def no_sha256sum(self):
        """From now on the TV has no sha256sum in /usr/bin or /bin."""
        self.set_sha256sum(None)

    def plant_on_path(self, name, text):
        """An executable `name` first on PATH for every run, as something on the TV could plant it."""
        self._write(os.path.join(self.dir, 'planted', _plain(name, 'command')), text, 0o755)

    def owned_by_owner(self, tv_path):
        """From now on the fake ls shows tv_path as owned by the TV's owner user (5001), not root."""
        self.tv_path(tv_path)
        self._write(os.path.join(self.state, 'owned-by-owner'), tv_path + '\n', append=True)

    def swap_after_checksum(self, tv_path, content):
        """Right after sha256sum has checked the file at tv_path, `content` is written over it, once."""
        self.tv_path(tv_path)
        self._write(os.path.join(self.state, 'swap.content'), content)
        self._write(os.path.join(self.state, 'swap.path'), tv_path)

    def swap_upload(self, name, content):
        """The next `tv push SRC name` lands `content` in the upload folder instead of SRC, once."""
        self._write(os.path.join(self.state, 'push-swap', _plain(name, 'upload name')), content)

    def require_probe(self, sha=''):
        """From now on the fake dotnet records the sha256 of every Probe.dll it runs (probe_runs()), and with `sha`
        refuses any other (exit 1)."""
        self._write(os.path.join(self.state, 'probe.require'), sha)

    def probe_runs(self):
        path = os.path.join(self.state, 'probe-runs')
        return self._read(path).split() if self._exists(path) else []

    def set_tv_build(self, build):
        """The firmware build in the fake TV's /proc/target_version."""
        self.set_target_version('T-PTMDEUC_RELEASE_%s_SAMPLE\n' % build)

    def set_target_version(self, text):
        """/proc/target_version on the fake TV, as it is."""
        self._write(self.tv_path('/proc/target_version'), text)

    def original(self):
        """original.txt on the fake TV, or None."""
        path = self.tv_path(self.lists['state'] + '/original.txt')
        return self._read(path) if self._exists(path) else None

    def write_original(self, text):
        """original.txt on the fake TV, as originals.sh leaves it (folder 700, file 600), with any content."""
        self._write(self.tv_path(self.lists['state'] + '/original.txt'), text, 0o600)
        self._chmod(self.tv_path(self.lists['state']), 0o700)

    def set_list(self, name, items):
        """Change a list in this fake TV's frame.sh (APPS, PREFS, STOPS, MASKS, HOME_KEYS). items: strings, or tuples
        for PREFS (key, type, off) and STOPS (unit, marker). Only the list changes, not the fake TV: add what it needs
        with set_app, set_pref, set_unit."""
        assert name in LISTS, name
        rows = [' '.join(i) if isinstance(i, (tuple, list)) else i for i in items]
        for row in rows:
            assert re.fullmatch(r"[A-Za-z0-9_./@:-]+( [A-Za-z0-9_./@:-]+)*", row), row
        body = '\n' + ''.join(r + '\n' for r in rows) if LISTS[name] == 'lines' else ' '.join(rows)
        path = os.path.join(self.scripts, 'frame.sh')
        text, n = re.subn(r"(?m)^%s='[^']*'" % name, lambda m: "%s='%s'" % (name, body), self._read(path))
        assert n == 1, name
        self._write(path, text)
        self.lists = frame_lists(self._p(path))

    # Faults and the call log

    def fault(self, fake, mode, match='*', nth='*'):
        """Make `fake` misbehave (see root_fakes/fakelib.sh). match: a shell pattern for its arguments joined by
        spaces (sqlite3: and its SQL); nth: only the Nth call that matches."""
        assert mode in ('fail', 'empty', 'garbage', 'kill', 'fail-after', 'kill-after'), mode
        assert '\n' not in match
        self._write(os.path.join(self.state, 'faults'), '%s %s %s %s\n' % (fake, mode, nth, match), append=True)

    def clear_faults(self):
        for name in self._listdir(self.state):
            if name == 'faults' or name.startswith('count.'):
                self._remove(os.path.join(self.state, name))

    def calls(self, name=None):
        """Every fake call so far, in order, as tuples (name, arg, ...); `!fault` lines say a rule hit the call
        before them."""
        rows = [tuple(line.split('\t')) for line in self._read(os.path.join(self.state, 'calls.log')).splitlines()]
        return [r for r in rows if name is None or r[0] == name]

    def clear_calls(self):
        self._write(os.path.join(self.state, 'calls.log'), '')

    def writes(self):
        """The calls that change the TV: vconftool set, sqlite3 without -readonly, systemctl other than reading it,
        Probe's set-home."""
        out = []
        for c in self.calls():
            if (c[0] == 'vconftool' and c[1:2] == ('set',)
                    or c[0] == 'sqlite3' and '-readonly' not in c
                    or c[0] == 'systemctl' and not {'is-active', 'is-enabled', 'cat'} & set(c)
                    or c[0] == 'dotnet' and 'set-home' in c):
                out.append(c)
        return out

    # The fake TV's state

    def db(self, which):
        path = self._p(self.tv_path(self.lists[which]))
        for suffix in ('-journal', '-wal', '-shm'):
            self._p(path + suffix)   # sqlite writes these next to it: no link there either
        return sqlite3.connect(path)

    def _make_registry(self):
        self._mkdirs(os.path.dirname(self.tv_path(self.lists['registry'])))
        with self.db('registry') as c:
            c.execute('CREATE TABLE package_app_info (app_id TEXT PRIMARY KEY NOT NULL, app_component TEXT, '
                      "app_disable TEXT NOT NULL DEFAULT 'false', app_onboot TEXT NOT NULL DEFAULT 'false', "
                      "app_autorestart TEXT NOT NULL DEFAULT 'false', package TEXT)")
            # A mix of onboot/autorestart, so a value put back in the wrong column shows.
            for i, app in enumerate(self.lists['apps']):
                c.execute('INSERT INTO package_app_info VALUES (?, ?, ?, ?, ?, ?)',
                          (app, 'svcapp', 'false', 'true' if i % 3 else 'false', 'true' if i % 2 else 'false', app))
            for app in (self.lists['frame_tv'],) + OTHER_APPS:
                c.execute('INSERT INTO package_app_info VALUES (?, ?, ?, ?, ?, ?)',
                          (app, 'uiapp', 'false', 'false', 'false', app))
        c.close()

    def _make_was(self):
        with self.db('was') as c:
            c.execute('CREATE TABLE WASConfigTable (name TEXT PRIMARY KEY NOT NULL, value TEXT)')
            c.execute('INSERT INTO WASConfigTable VALUES (?, ?)',
                      ('RESERVED_18', '{"rsp":{"country":"NO","preloadByCountry":"true","list":[1,2]}}'))
            c.execute('INSERT INTO WASConfigTable VALUES (?, ?)', ('RESERVED_1', '{"rsp":{}}'))
        c.close()

    def _rows(self, which, sql):
        with self.db(which) as c:
            rows = c.execute(sql).fetchall()
        c.close()
        return rows

    def app(self, app_id):
        """'disable onboot autorestart' as the scripts read it, or None when the app isn't there."""
        with self.db('registry') as c:
            row = c.execute('SELECT app_disable, app_onboot, app_autorestart FROM package_app_info WHERE app_id=?',
                            (app_id,)).fetchone()
        c.close()
        return ' '.join(row) if row else None

    def set_app(self, app_id, row):
        """row: 'disable onboot autorestart', or None to remove the app."""
        with self.db('registry') as c:
            c.execute('DELETE FROM package_app_info WHERE app_id=?', (app_id,))
            if row is not None:
                c.execute('INSERT INTO package_app_info (app_id, app_disable, app_onboot, app_autorestart) '
                          'VALUES (?, ?, ?, ?)', [app_id] + row.split())
        c.close()

    def remove_app(self, app_id):
        self.set_app(app_id, None)

    def preload(self):
        with self.db('was') as c:
            row = c.execute("SELECT json_extract(value, '$.rsp.preloadByCountry') FROM WASConfigTable "
                            "WHERE name='RESERVED_18'").fetchone()
        c.close()
        return row[0] if row else None

    def set_preload(self, value):
        with self.db('was') as c:
            c.execute("UPDATE WASConfigTable SET value=json_set(value, '$.rsp.preloadByCountry', ?) "
                      "WHERE name='RESERVED_18'", (value,))
        c.close()

    def _vconf(self, key):
        return os.path.join(self.state, 'vconf', _plain(key, 'vconf key'))

    def pref(self, key):
        """The value vconftool get would show (bools as stored: 0/1), or None."""
        path = self._vconf(key)
        return self._read(path).rstrip('\n').split(' ', 1)[1] if self._exists(path) else None

    def set_pref(self, key, value, type_='string'):
        self._write(self._vconf(key), '%s %s\n' % (type_, value))

    def remove_pref(self, key):
        self._remove(self._vconf(key))

    def marker(self, marker):
        return self._exists(self.tv_path('%s/%s' % (self.lists['markers'], marker)))

    def _unit_dir(self, unit):
        assert re.fullmatch(r'[A-Za-z0-9@_:-][A-Za-z0-9@._:-]*', unit) and '..' not in unit, unit
        return os.path.join(self.state, 'systemd', unit)

    def unit(self, unit):
        """(is-active, is-enabled) as systemctl would print them."""
        d = self._unit_dir(unit)
        if not self._isdir(d):
            return None
        enabled = self._read(os.path.join(d, 'mask' if self._exists(os.path.join(d, 'mask')) else 'enabled'))
        return self._read(os.path.join(d, 'active')).strip(), enabled.strip()

    def set_unit(self, unit, active, enabled, unit_file=None):
        d = self._unit_dir(unit)
        self._write(os.path.join(d, 'active'), active + '\n')
        self._write(os.path.join(d, 'enabled'), enabled + '\n')
        if unit_file is not None:
            self._write(os.path.join(d, 'unit'), unit_file)

    def remove_unit(self, unit):
        """The unit is gone from the TV: systemctl knows nothing about it."""
        self._rmtree(self._unit_dir(unit))

    def units(self):
        return self._listdir(os.path.join(self.state, 'systemd'))

    def reboot(self):
        """A restart (not standby): masks in /run and memory/ keys are gone, and each enabled unit starts unless its
        ConditionPathExists=! marker is there."""
        for unit in self.units():
            d = self._unit_dir(unit)
            mask = os.path.join(d, 'mask')
            if self._exists(mask) and self._read(mask).strip() == 'masked-runtime':
                self._remove(mask)
            unit_file = os.path.join(d, 'unit')
            stop = re.findall(r'(?m)^\s*ConditionPathExists=!(\S+)\s*$', self._read(unit_file)) \
                if self._exists(unit_file) else []
            runs = (not self._exists(mask) and self._read(os.path.join(d, 'enabled')).strip() == 'enabled'
                    and not (stop and self._exists(self.tv_path(stop[0]))))
            self._write(os.path.join(d, 'active'), ('active' if runs else 'inactive') + '\n')
        self._rmtree(os.path.join(self.state, 'vconf', 'memory'))
        self._write(self.tv_path('/proc/uptime'), '25.00 80.00\n')

    def home(self):
        return self._read(os.path.join(self.state, 'home')).strip()

    def _walk(self, top):
        """(path, is a link) for every file below top, without following links."""
        if not self._isdir(top):
            return
        for folder, dirs, files in os.walk(self._p(top)):
            for name in sorted(dirs + files):
                path = os.path.join(folder, name)
                if os.path.islink(path):
                    yield path, True
                elif name in files:
                    yield path, False

    def _vconf_all(self):
        top = os.path.join(self.state, 'vconf')
        return {os.path.relpath(p, top): 'link to ' + os.readlink(p) if link else self._read(p).rstrip('\n')
                for p, link in self._walk(top)}

    def _files(self):
        """Every file in the fake TV that the parts below don't already cover, with a hash of its content."""
        skip = [self.tv_path(p) + '/' for p in (self.lists['state'], self.lists['markers'],
                                                '/opt/usr/share/quiet-tizen-backups',
                                                '/home/owner/share/tmp/sdk_tools')]
        dbs = {self.tv_path(self.lists['registry']), self.tv_path(self.lists['was'])}
        out = {}
        for path, link in self._walk(self.root):
            if any(path.startswith(s) for s in skip) or path in dbs or any(path.startswith(d + '-') for d in dbs):
                continue
            out[path[len(self.root):]] = 'link to ' + os.readlink(path) if link else sha256(self._read_bytes(path))[:16]
        return out

    def snapshot(self):
        """The whole fake TV in one dict: every registry row, the web app table, every vconf key, every unit, every
        marker file, Home, and every other file in the fake TV (but the root scripts' own folder, the backups and
        uploads). Equal before apply and after restore when nothing was lost. 'apps', 'prefs', 'home keys' and
        'markers' are views by frame.sh's lists as they are now."""
        l = self.lists
        markers = self.tv_path(l['markers'])
        return {
            'registry': self._rows('registry', 'SELECT * FROM package_app_info ORDER BY app_id'),
            'was': self._rows('was', 'SELECT * FROM WASConfigTable ORDER BY name'),
            'vconf': self._vconf_all(),
            'units': {u: self.unit(u) for u in self.units()},
            'marker files': self._listdir(markers) if self._isdir(markers) else None,
            'home main': self.home(),
            'files': self._files(),
            'apps': {r[0]: ' '.join(r[2:5]) for r in self._rows('registry', 'SELECT * FROM package_app_info')},
            'prefs': {k: self.pref(k) for k, _, _ in l['prefs']},
            'preload': self.preload(),
            'markers': {m: self.marker(m) for _, m in l['stops']},
            'home keys': {k: self.pref(k) for k in l['home_keys']},
        }


class FakeRootSh(FakeTV):
    """tools/root/root.sh from a copy of tools/root/ (root.sh, tv/, runtime-check.patch, root.example.env, and a
    root.local.env from the example with TV_IP=127.0.0.1), with a work/ tree as an earlier prepare() left it: sdb and
    the Mac's dotnet in place (fakes; root_fakes/mac-dotnet builds Probe), frame-privacy and quiet-tizen as folders
    that the fake git reports at the pinned commits, quiet-tizen's tools/tv.py the fake one, its build.py a fake that
    writes the payload (root_fakes/qt-build.py), the profile and Probe's sources, and the profile, payload and Probe
    already built, without a record of what they were built from. root.sh runs unchanged; the real tools/root/work/ is
    never read (the sandbox denies it). The copy's tv/ is self.scripts, so set_list changes what root.sh sends."""

    def __init__(self, shell='/bin/sh', build=None, bool_words=False, plain_vconf=False):
        require_tools()
        self.repo = make_temp('roottv-repo-')
        try:
            here = os.path.join(self.repo, 'tools', 'root')
            os.makedirs(here)   # a fresh folder: nothing has run in it yet
            for name in ('root.sh', 'runtime-check.patch', 'root.example.env'):
                shutil.copy(os.path.join(TOOLS_ROOT, name), here)
            shutil.copytree(os.path.join(TOOLS_ROOT, 'tv'), os.path.join(here, 'tv'))
            env_text = re.sub(r'(?m)^TV_IP=.*$', 'TV_IP=127.0.0.1', read(os.path.join(here, 'root.example.env')))
            write(os.path.join(here, 'root.local.env'), env_text)
            super().__init__(shell, None, build, bool_words, _scripts_at=os.path.join(here, 'tv'),
                             plain_vconf=plain_vconf)
        except BaseException:
            remove_temp(self.repo)
            raise
        self.here = here
        self.work = os.path.join(here, 'work')
        self.qt = os.path.join(self.work, 'frame-privacy', 'quiet-tizen')
        root_sh = self._read(os.path.join(here, 'root.sh'))
        self.pins = {k: re.search(r'(?m)^%s=(\S+)$' % k, root_sh).group(1) for k in ('FP_COMMIT', 'QT_COMMIT')}
        self._mkdirs(os.path.join(self.work, 'sdb-zip', 'data', 'tools'))
        os.symlink(os.path.join(FAKES, 'sdb'), self._p(os.path.join(self.work, 'sdb-zip', 'data', 'tools', 'sdb')))
        self._mkdirs(os.path.join(self.work, 'dotnet'))
        os.symlink(os.path.join(FAKES, 'mac-dotnet'), self._p(os.path.join(self.work, 'dotnet', 'dotnet')))
        self._mkdirs(os.path.join(self.work, 'frame-privacy', '.git'))
        self._mkdirs(os.path.join(self.qt, '.git'))
        self._write(os.path.join(self.qt, 'tools', 'tv.py'), read(os.path.join(FAKES, 'tv.py')))
        self._write(os.path.join(self.qt, 'recipes', 'snapshot.sh'), read(os.path.join(FAKES, 'snapshot.sh')))
        self._write(os.path.join(self.qt, 'tools', 'build.py'), read(os.path.join(FAKES, 'qt-build.py')))
        self.put_qt('launcher/probe/Probe.cs', 'class Probe {}\n')
        self.put_qt('launcher/probe/Probe.csproj', '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>'
                    'net6.0</TargetFramework></PropertyGroup></Project>\n')
        self.put_qt('profiles/tq43ls03bguxxc-1720.7.json', '{"model": "TQ43LS03BGUXXC", "build": "x"}\n')
        self._write(os.path.join(self.qt, '.local', 'frame-profile.json'), '{"model": "fake"}\n')
        self._write(os.path.join(self.qt, '.local', 'build', 'payloads', 'SamsungTvRootAgent.dll'),
                    'fake payload\n')
        self.put_work('probe/Probe.dll', 'fake Probe\n')
        self.put_work('probe/Probe.runtimeconfig.json', '{}\n')

    def cleanup(self):
        try:
            super().cleanup()
        finally:
            remove_temp(self.repo)

    def writable(self):
        return [self.dir, self.repo]

    def env(self, **extra):
        pins = {'FAKE_FP_COMMIT': self.pins['FP_COMMIT'], 'FAKE_QT_COMMIT': self.pins['QT_COMMIT']}
        pins.update(extra)
        return super().env(**pins)

    def root_sh(self, *args, timeout=TIMEOUT, **env):
        """root.sh ARGS under /bin/sh, as the owner runs it, with any extra environment (e.g. FAKE_QT_COMMIT to make
        the fake git report another commit). Its own session, so a `tv kill` fault stops it."""
        return self._run(['/bin/sh', os.path.join(self.here, 'root.sh')] + list(args), cwd=self.repo,
                         timeout=timeout, env=self.env(**env))

    def set_local_env(self, **values):
        """Values in the copy's root.local.env, e.g. set_local_env(TV_BUILD='20991231'): the line is replaced, or
        added."""
        path = os.path.join(self.here, 'root.local.env')
        text = self._read(path)
        for key, value in values.items():
            assert re.fullmatch(r'[A-Z_][A-Z0-9_]*', key), key
            line = '%s=%s' % (key, shlex.quote(str(value)))
            text, n = re.subn(r'(?m)^%s=.*$' % key, lambda m: line, text)
            if not n:
                text += ('' if text.endswith('\n') else '\n') + line + '\n'
        self._write(path, text)

    def probe_header(self):
        """What root.sh sends: the checksums of Probe as built in this copy's work/ (none before it is built)."""
        files = [os.path.join(self.work, 'probe', n) for n in ('Probe.dll', 'Probe.runtimeconfig.json')]
        if not all(self._exists(f) for f in files):
            return ''
        return 'PROBE_DLL_SHA256=%s\nPROBE_CONFIG_SHA256=%s\n' % tuple(sha256(self._read_bytes(f)) for f in files)

    def set_pin(self, name, commit):
        """A new pinned commit in this copy's root.sh (FP_COMMIT or QT_COMMIT); the fake git reports it too."""
        assert name in self.pins and re.fullmatch(r'[0-9a-f]{40}', commit), (name, commit)
        path = os.path.join(self.here, 'root.sh')
        text, n = re.subn(r'(?m)^%s=\S+$' % name, '%s=%s' % (name, commit), self._read(path))
        assert n == 1, name
        self._write(path, text)
        self.pins[name] = commit

    def put_qt(self, name, text):
        """A file in this copy's quiet-tizen tree, e.g. launcher/probe/Probe.cs."""
        self._write(os.path.join(self.qt, _plain(name, 'quiet-tizen file')), text)

    def qt_file(self, name):
        """A file in this copy's quiet-tizen tree, or None."""
        path = os.path.join(self.qt, _plain(name, 'quiet-tizen file'))
        return self._read(path) if self._exists(path) else None

    def put_work(self, name, text):
        """A file in this copy's tools/root/work/ (the Mac side), e.g. original.txt."""
        self._write(os.path.join(self.work, _plain(name, 'work file')), text)

    def work_file(self, name):
        """A file in this copy's tools/root/work/, or None."""
        path = os.path.join(self.work, _plain(name, 'work file'))
        return self._read(path) if self._exists(path) else None

    def tv_calls(self):
        """root.sh's calls to the TV, in order: ('exec', 'privacy.sh restore'), ('command', 'cat ...'),
        ('push', 'SRC NAME'), ('pull', 'TVPATH DEST'), ('root-check', '')..."""
        out = []
        for c in self.calls('tv'):
            args = list(c[1:])
            while args[:1] and args[0] in ('--host', '--firmware', '--profile'):
                args = args[2:]
            if args[:2] == ['exec', '--script']:
                out.append(('exec', ' '.join([args[2]] + args[4::2])))
            elif args[:2] == ['exec', '--command']:
                out.append(('command', args[2]))
            else:
                out.append((args[0], ' '.join(args[1:])))
        return out
