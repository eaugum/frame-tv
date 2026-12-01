"""Fake quiet-tizen tools/tv.py for the root harness (tools/tests/roottv.py): runs what root.sh sends to the TV on this
Mac, inside the fake TV, with no sdb and no network. (prepare() greps tv.py for DEFAULT_PROFILE, so: DEFAULT_PROFILE.)

  [--host H] [--firmware F] [--profile P] exec --script FILE [--arg A]...   FILE, with the TV's paths redirected
  ...                                     exec --command STRING             STRING, the same way
  ...                                     push SRC NAME                     SRC to the TV's sdk_tools/quiet-tizen/NAME;
                                                                            or, with $FAKE_STATE/push-swap/NAME
                                                                            (roottv's swap_upload), that file
  ...                                     pull TVPATH DEST                  a file from the fake TV to DEST (under cwd)
  ...                                     root-check | doctor               a fixed answer

Scripts run as $FAKE_TV_SH (the TV's POSIX sh stand-in) in a session of their own, from the fake TV's root. It runs
in a sandbox (root_fakes/fakeproc.py): the harness's, or, started outside one, its own, which lets it write only to
$FAKE_WRITABLE (folders separated by ":"; by default the folder FAKE_ROOT and FAKE_STATE are in). It refuses (exit 99)
a redirected TV path with "..", a push NAME that isn't a plain file name, a pull from outside the fake TV and a pull
DEST outside the working folder. The call is logged and faults apply as for the other fakes (fakelib.sh), under the
name `tv`, matched against the arguments with a script named after the TV script it is (frame.sh+privacy.sh shows as
privacy.sh). A `kill` fault, or a fake's kill inside a TV script, stops and kills everything that run started.
"""
import fnmatch
import os
import re
import shutil
import subprocess
import sys
import time


def die(message):
    print('fake tv: refusing to run: %s' % message, file=sys.stderr)
    sys.exit(99)


def env_dir(name):
    value = os.environ.get(name, '')
    if not value.startswith('/') or value == '/' or os.path.normpath(value) != value:
        die('%s must be an absolute path without .. (it is %r)' % (name, value))
    return value


sys.dont_write_bytecode = True   # nothing written next to the fakes
sys.path.insert(0, env_dir('FAKE_BIN'))
import fakeproc  # noqa: E402

ROOT = env_dir('FAKE_ROOT')
STATE = env_dir('FAKE_STATE')


def contain():
    """Into a sandbox, unless already in one (the harness's)."""
    if fakeproc.sandboxed():
        return
    if os.environ.get('FAKE_WRITABLE'):
        writable = os.environ['FAKE_WRITABLE'].split(':')
    elif os.path.dirname(ROOT) == os.path.dirname(STATE):
        writable = [os.path.dirname(ROOT)]
    else:
        die('set FAKE_WRITABLE')
    for w in writable:
        if not w.startswith('/') or w == '/' or os.path.normpath(w) != w:
            die('FAKE_WRITABLE must be absolute folders without .. (%r)' % w)
    try:
        prefix = fakeproc.sandbox_argv(writable)
    except fakeproc.Uncontained as e:
        die(e)
    if prefix:
        os.execv(prefix[0], prefix + [sys.executable, os.path.abspath(__file__)] + sys.argv[1:])


contain()
SH = os.environ.get('FAKE_TV_SH', '/bin/sh')
UPLOADS = '/home/owner/share/tmp/sdk_tools/quiet-tizen'


class Refused(Exception):
    pass


def log(*fields):
    with open(os.path.join(STATE, 'calls.log'), 'a') as f:
        f.write('\t'.join(str(x).replace('\n', ' ').replace('\t', ' ') for x in fields) + '\n')


def fault(text):
    """The mode of the first fault rule for `tv` that hits this call, as fakelib.sh counts them, or None."""
    path = os.path.join(STATE, 'faults')
    if not os.path.exists(path):
        return None
    with open(path) as f:
        rules = f.read().split('\n')
    for i, line in enumerate(rules, 1):
        parts = line.split(' ', 3)
        if len(parts) < 4 or parts[0] != 'tv' or not fnmatch.fnmatchcase(text, parts[3]):
            continue
        counter = os.path.join(STATE, 'count.%d' % i)
        n = int(open(counter).read()) + 1 if os.path.exists(counter) else 1
        with open(counter, 'w') as f:
            f.write('%d\n' % n)
        if parts[2] in ('*', str(n)):
            log('!fault', 'tv', parts[1])
            return parts[1]
    return None


def kill_root_sh():
    """Interrupted on the Mac side: the harness stops and kills root.sh and all it started (fakelib.sh's fake_kill)."""
    open(os.path.join(STATE, 'kill.root-sh'), 'w').close()
    time.sleep(30)
    sys.exit(137)


def run_killable(argv, flag, **kwargs):
    """argv in a session of its own, stopped and killed with all it started when a fake asks for it with `flag`;
    when it ends, whatever it left running goes too."""
    p = subprocess.Popen(argv, start_new_session=True, **kwargs)
    why, code = fakeproc.watch(p, flag, float('inf'))
    if why == 'flag':
        os.remove(flag)
    return code


def redirect(text):
    """text with its TV paths moved into the fake TV; Refused when one of them has a ".." segment."""
    out = subprocess.run(['sed', '-E', '-f', os.path.join(STATE, 'redirect.sed')], input=text, text=True,
                         capture_output=True, check=True).stdout
    for path in re.findall(re.escape(ROOT) + r'(/[^\s\'"`;|&<>()$]*)', out):
        if '..' in path.split('/'):
            raise Refused('a TV path with "..": %s' % path)
    return out


def on_tv(path):
    """Where TV path `path` is in the fake TV; Refused for anything that isn't a plain path inside it."""
    if not path.startswith('/'):
        raise Refused('%s: not an absolute TV path' % path)
    moved = redirect(path).strip()
    if (not moved.startswith(ROOT + '/') or os.path.normpath(moved) != moved
            or not os.path.realpath(moved).startswith(os.path.realpath(ROOT) + '/')):
        raise Refused('%s: not a path on the fake TV (or a link out of it)' % path)
    return moved


def under_cwd(dest):
    """DEST for pull: a relative path that stays in the working folder."""
    here = os.path.realpath(os.getcwd())
    full = os.path.realpath(os.path.join(here, dest))
    if os.path.isabs(dest) or '..' in dest.split('/') or not full.startswith(here + '/'):
        raise Refused('%s: pull only writes under the working folder' % dest)
    return full


def script_name(path):
    """privacy.sh for a copy of frame.sh + privacy.sh (what root.sh's tvscript sends, after the Probe checksums it puts
    in front), else the file's own name."""
    folder = os.environ.get('FAKE_TV_SCRIPTS')
    text = re.sub(r'\A(PROBE_[A-Z]+_SHA256=[0-9a-f]{64}\n)+', '', open(path).read())
    if folder:
        frame = open(os.path.join(folder, 'frame.sh')).read()
        for name in sorted(os.listdir(folder)):
            if name != 'frame.sh' and text == frame + open(os.path.join(folder, name)).read():
                return name
    return os.path.basename(path)


def run_on_tv(argv):
    env = dict(os.environ, FAKE_IN_TV_SCRIPT='1')
    code = run_killable(argv, os.path.join(STATE, 'kill.tv-script'), cwd=ROOT, env=env)
    if code < 0:
        print('fake tv: the TV script was killed (signal %d): interrupted' % -code, file=sys.stderr)
        return 255
    return code


def main(args):
    while args and args[0] in ('--host', '--firmware', '--profile'):
        args = args[2:]
    if not args:
        sys.exit('fake tv: no command')
    shown, script, command, extra = list(args), None, None, []
    if args[0] == 'exec':
        rest = args[1:]
        while rest:
            if rest[0] == '--script':
                script = rest[1]
                shown[shown.index('--script') + 1] = script_name(script)
            elif rest[0] == '--command':
                command = rest[1]
            elif rest[0] == '--arg':
                extra.append(rest[1])
            else:
                sys.exit('fake tv: exec %s is not modelled' % rest[0])
            rest = rest[2:]
    log('tv', *shown)
    mode = fault(' '.join(shown))
    if mode == 'fail':
        print('tv: injected failure', file=sys.stderr)
        return 1
    if mode == 'empty':
        return 0
    if mode == 'garbage':
        print('garbage: ~#%!& not what the TV prints')
        return 0
    if mode == 'kill':
        kill_root_sh()

    if args[0] == 'exec' and script:
        run = os.path.join(STATE, 'run-%d.sh' % os.getpid())
        with open(run, 'w') as f:
            f.write(redirect(open(script).read()))
        code = run_on_tv([SH, run] + extra)
        os.remove(run)
    elif args[0] == 'exec' and command is not None:
        code = run_on_tv([SH, '-c', redirect(command)])
    elif args[0] == 'push':
        if len(args) != 3 or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', args[2]):
            raise Refused('push NAME must be a plain file name: %s' % ' '.join(args[1:]))
        dest = os.path.join(on_tv(UPLOADS), args[2])
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(args[1], dest)
        swap = os.path.join(STATE, 'push-swap', args[2])
        if os.path.isfile(swap):   # someone on the TV replaces the upload before root copies it
            shutil.copyfile(swap, dest)
            os.remove(swap)
            log('!swap', dest)
        code = 0
    elif args[0] == 'pull':
        if len(args) != 3:
            raise Refused('pull needs TVPATH DEST')
        src, dest = on_tv(args[1]), under_cwd(args[2])
        try:
            shutil.copyfile(src, dest)
            code = 0
        except OSError as e:
            print('fake tv: pull failed: %s' % e, file=sys.stderr)
            code = 1
    elif args[0] == 'root-check':
        print('uid=0(root) gid=0(root) (fake TV)')
        code = 0
    elif args[0] == 'doctor':
        print('doctor: the fake TV answers')
        code = 0
    else:
        sys.exit('fake tv: %s is not modelled' % ' '.join(args))

    if mode == 'fail-after':
        print('tv: injected failure (after doing it)', file=sys.stderr)
        return 1
    if mode == 'kill-after':
        kill_root_sh()
    return code


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except Refused as e:
        print('fake tv: refusing %s' % e, file=sys.stderr)
        sys.exit(99)
