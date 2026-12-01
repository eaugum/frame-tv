"""The root harness (roottv.py) and today's behaviour of tools/root/ on its fake TV.

1. The TV scripts, as root.sh sends them, under /bin/sh and dash: originals.sh records the TV's values once; privacy.sh,
   home.sh and masks.sh apply and restore, and restore puts every value back; status changes nothing.
2. root.sh check, apply, status and restore end to end, unchanged, against the fake tv.py: no sdb, network or TV.
3. The harness itself: TV paths stay inside the fake TV, and each kind of injected fault reaches the script.
4. Containment: the fakes and the fake tv.py refuse paths out of the fake TV, every run is in a sandbox, a kill or a
   timeout leaves nothing running, and no roottv-* folder is left behind.

The long runs start side by side when the module loads (roottv.background) and the tests read their results.
Nothing real is touched: see roottv.py for how.
"""
import concurrent.futures
import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import roottv  # noqa: E402

SHELLS = ['/bin/sh', roottv.DASH or 'dash']


def tv_cycle(shell, bool_words=False):
    """Every TV script once, in root.sh's order: record, apply, status, restore. bool_words: vconftool shows bools
    as True/False, and one bool preference starts off, so restore meets both words."""
    tv = roottv.FakeTV(shell, bool_words=bool_words)
    try:
        if bool_words:
            tv.set_pref([k for k, t, _ in tv.lists['prefs'] if t == 'bool'][0], '0', 'bool')
        out = {'initial': tv.snapshot(), 'lists': tv.lists}
        tv.put_probe()
        out['originals'] = tv.run('originals.sh')
        out['original'] = tv.original()
        out['originals again'] = tv.run('originals.sh')
        out['original again'] = tv.original()
        for script in ('privacy.sh', 'home.sh', 'masks.sh'):
            out[script + ' apply'] = tv.run(script, 'apply')
        out['applied'] = tv.snapshot()
        tv.clear_calls()
        for script in ('privacy.sh', 'home.sh', 'masks.sh'):
            out[script + ' status'] = tv.run(script, 'status')
        out['status writes'] = tv.writes()
        out['after status'] = tv.snapshot()
        tv.clear_calls()
        for script in ('masks.sh', 'home.sh', 'privacy.sh'):
            out[script + ' restore'] = tv.run(script, 'restore')
        out['restore calls'] = tv.calls()
        out['restored'] = tv.snapshot()
        return out
    finally:
        tv.cleanup()


def root_sh_apply_restore():
    tv = roottv.FakeRootSh()
    try:
        out = {'initial': tv.snapshot()}
        out['apply'] = tv.root_sh('apply')
        out['apply calls'] = tv.tv_calls()
        out['applied'] = tv.snapshot()
        out['original'] = tv.original()
        copy = os.path.join(tv.work, 'original.txt')
        out['mac copy'] = roottv.read(copy) if os.path.exists(copy) else None
        tv.clear_calls()
        out['restore'] = tv.root_sh('restore')
        out['restore calls'] = tv.tv_calls()
        out['restored'] = tv.snapshot()
        out['sdb'] = tv.calls('sdb')
        return out
    finally:
        tv.cleanup()


def root_sh_check_status():
    tv = roottv.FakeRootSh()
    try:
        out = {'check': tv.root_sh('check'), 'check writes': tv.writes()}
        tv.root_sh('apply')
        before = tv.snapshot()
        tv.clear_calls()
        out['status'] = tv.root_sh('status')
        out['status writes'] = tv.writes()
        out['status changed'] = tv.snapshot() != before
        return out
    finally:
        tv.cleanup()


def root_sh_other_build():
    tv = roottv.FakeRootSh(build='20991231')
    try:
        out = {'apply': tv.root_sh('apply'), 'writes': tv.writes(), 'calls': tv.tv_calls()}
        tv.clear_calls()
        out.update({'restore': tv.root_sh('restore'), 'restore writes': tv.writes(), 'restore calls': tv.tv_calls()})
        return out
    finally:
        tv.cleanup()


def with_fault(script, action, *fault, prepare=None):
    """script ACTION on a fresh fake TV with its originals recorded, after fault(*fault)."""
    tv = roottv.FakeTV()
    try:
        tv.put_probe()
        if script != 'originals.sh':
            assert tv.run('originals.sh').code == 0
        if prepare:
            prepare(tv)
        tv.clear_calls()
        tv.fault(*fault)
        args = (action,) if action else ()
        return {'result': tv.run(script, *args), 'calls': tv.calls(), 'state': tv.snapshot(),
                'original': tv.original()}
    finally:
        tv.cleanup()


def root_sh_with_tv_fault():
    tv = roottv.FakeRootSh()
    try:
        assert tv.root_sh('apply').code == 0
        tv.clear_calls()
        tv.fault('tv', 'fail', '*home.sh*restore*')
        return {'restore': tv.root_sh('restore'), 'calls': tv.calls()}
    finally:
        tv.cleanup()


def root_sh_killed():
    tv = roottv.FakeRootSh()
    try:
        tv.fault('tv', 'kill', '*privacy.sh*apply*')
        return {'apply': tv.root_sh('apply'), 'calls': tv.tv_calls(), 'state': tv.snapshot()}
    finally:
        tv.cleanup()


def escapes():
    """Paths out of the fake TV, each through the fake that has to refuse it, and every fake with an environment that
    would point it at the Mac. Every target is inside this fake TV's own roottv-* folder, so even a broken check puts
    nothing outside it at stake."""
    tv = roottv.FakeTV()
    try:
        reg = '"$FAKE_ROOT%s"' % tv.lists['registry']
        tries = {
            'vconftool get ..': 'vconftool get db/../../../escaped-get',
            'vconftool set ..': 'vconftool set -f -t string db/../../../escaped-vconf pwned',
            'vconftool set odd key': 'vconftool set -f -t string "db/x;escaped" pwned',
            'systemctl mask ..': 'systemctl mask --runtime ../../escaped-unit',
            'systemctl mask /': 'systemctl mask --runtime a/escaped-unit',
            'sqlite3 ..': 'sqlite3 "$FAKE_ROOT/../escaped.db" "CREATE TABLE t(x);"',
            'sqlite3 outside the TV': 'sqlite3 "$FAKE_STATE/escaped.db" "CREATE TABLE t(x);"',
            'sqlite3 ATTACH': 'sqlite3 %s "ATTACH \'$FAKE_STATE/escaped-attach.db\' AS x; CREATE TABLE x.t(y);"' % reg,
            'sqlite3 dot-command': 'printf ".output %%s/escaped-dot\\nSELECT 1;\\n" "$FAKE_STATE" | sqlite3 %s' % reg,
            'sqlite3 -cmd': 'sqlite3 -cmd ".output $FAKE_STATE/escaped-cmd" %s "SELECT 1;"' % reg,
            'sqlite3 ATTACH without a space': 'sqlite3 %s "ATTACH\'$FAKE_STATE/escaped-a1.db\'AS x; '
                                              'CREATE TABLE x.t(y);"' % reg,
            'sqlite3 ATTACH with a comment': 'sqlite3 %s "ATTACH/**/\'$FAKE_STATE/escaped-a2.db\' AS x; '
                                             'CREATE TABLE x.t(y);"' % reg,
            'sqlite3 attach, newline': 'sqlite3 %s "attach\n\'$FAKE_STATE/escaped-a3.db\' as x; '
                                       'create table x.t(y);"' % reg,
            'sqlite3 VACUUM INTO': 'sqlite3 %s "VACUUM INTO \'$FAKE_STATE/escaped-vacuum.db\';"' % reg,
            'sqlite3 writefile()': 'sqlite3 %s "SELECT writefile(\'$FAKE_STATE/escaped-wf\', \'x\');"' % reg,
            'sqlite3 readfile()': 'sqlite3 %s "SELECT readfile(\'/etc/hosts\');"' % reg,
            'sqlite3 load_extension()': 'sqlite3 %s "SELECT load_extension(\'/x\');"' % reg,
            'sqlite3 on stdin': 'echo "vacuum into \'$FAKE_STATE/escaped-v2.db\';" | sqlite3 %s' % reg,
            'dotnet ..': 'dotnet "$FAKE_ROOT/../escaped/Probe.dll"',
            'tv push ..': 'echo pushed > src; python3 "$FAKE_BIN/tv.py" push src ../../../../../../../escaped-push',
            'tv push absolute': 'echo pushed > src; python3 "$FAKE_BIN/tv.py" push src "$FAKE_STATE/escaped-push"',
            'tv pull from the Mac': 'python3 "$FAKE_BIN/tv.py" pull /etc/hosts escaped-hosts',
            'tv pull ..': 'python3 "$FAKE_BIN/tv.py" pull /opt/../../fake/calls.log escaped-calls',
            'tv pull DEST absolute': 'python3 "$FAKE_BIN/tv.py" pull /proc/uptime "$FAKE_STATE/escaped-pull"',
            'tv pull DEST ..': 'mkdir -p w && cd w && python3 "$FAKE_BIN/tv.py" pull /proc/uptime ../escaped-pull',
            'tv exec ..': 'python3 "$FAKE_BIN/tv.py" exec --command "echo x > /opt/../../escaped-exec"',
            'tv script ..': 'printf "echo x > /opt/../../escaped-script\\n" > s.sh && '
                            'python3 "$FAKE_BIN/tv.py" exec --script s.sh',
        }
        out = {'tries': {name: tv.sh(command) for name, command in tries.items()}}
        bad = {}
        for fake, command in (('vconftool', 'vconftool get db/x'), ('systemctl', 'systemctl is-active a.service'),
                              ('sqlite3', 'sqlite3 -readonly /x "SELECT 1;"'), ('dotnet', 'dotnet /x/Probe.dll'),
                              ('id', 'id -u'), ('tv.py', 'python3 "%s/tv.py" root-check' % roottv.FAKES)):
            for var, value in (('FAKE_ROOT', ''), ('FAKE_ROOT', '/'), ('FAKE_ROOT', 'tv'),
                               ('FAKE_STATE', tv.state + '/../fake'), ('FAKE_BIN', '')):
                bad['%s with %s=%r' % (fake, var, value)] = tv.sh(command, **{var: value})
        out['bad env'] = bad
        out['left'] = sorted(os.path.relpath(os.path.join(d, n), tv.dir) for d, dirs, files in os.walk(tv.dir)
                             for n in dirs + files if 'escaped' in n)
        return out
    finally:
        tv.cleanup()


def sandbox_escapes():
    """What only the sandbox stops: plain Mac paths and cd .. from a TV script, the network, the owner's files, and
    tv.py started on its own. The canary is in another roottv-* folder."""
    tv = roottv.FakeTV()
    canary_dir = roottv.make_temp('roottv-canary-')
    try:
        canary = os.path.join(canary_dir, 'canary')
        roottv.write(canary, 'keep\n')
        up = os.path.relpath(canary, tv.root + '/opt')   # ../../../roottv-canary-.../canary
        roottv.write(os.path.join(tv.scripts, 'escape.sh'), 'rm -f %s; echo $? >&2\necho x > %s/from-script; '
                     'cd /opt/ && rm -f %s\n' % (canary, canary_dir, up))
        out = {
            'script': tv.run('escape.sh'),
            'command rm': tv.tv('exec', '--command', 'rm -f %s' % canary),
            'command write': tv.tv('exec', '--command', 'echo x > %s/from-command' % canary_dir),
            'command cd ..': tv.tv('exec', '--command', 'cd /opt/ && rm -f %s' % up),
            'command /opt/..': tv.tv('exec', '--command', 'rm -f /opt/%s' % up),
            'network': tv.sh('python3 -c "import socket; socket.create_connection((\'127.0.0.1\', 9))"'),
            'secrets': {p: tv.sh('ls -d %s' % p) for _, p in roottv.fakeproc.secret_paths()},
        }
        # tv.py started outside the harness's sandbox puts itself in one.
        p = subprocess.run([sys.executable, os.path.join(roottv.FAKES, 'tv.py'), 'exec', '--command',
                            'rm -f %s' % canary], env=tv.env(), cwd=tv.dir, capture_output=True, text=True,
                           timeout=roottv.TIMEOUT)
        out['tv.py alone'] = roottv.Result(p.returncode, p.stdout, p.stderr)
        out['canary'] = roottv.read(canary) if os.path.exists(canary) else None
        out['canary folder'] = sorted(os.listdir(canary_dir))
        return out
    finally:
        tv.cleanup()
        roottv.remove_temp(canary_dir)


def outside_tree(path):
    """{relative path: (mode, content or 'dir')} below path, without following links."""
    out = {}
    for folder, dirs, files in os.walk(path):
        for name in dirs + files:
            p = os.path.join(folder, name)
            st = os.lstat(p)
            content = 'dir' if name in dirs else roottv.read(p)
            out[os.path.relpath(p, path)] = (oct(st.st_mode), content)
    return out


# A TV script leaves a symlink out of the fake TV (the sandbox lets it: the link is inside its folder); then each
# helper, which runs outside the sandbox, has to refuse it. (plant: a TV command, OUT is the outside folder.)
DEPUTIES = {
    'state folder': ('rm -rf /opt/usr/share/frame-tv-root; ln -s OUT /opt/usr/share/frame-tv-root',
                     ['write_original', 'put_probe', 'original']),
    'original.txt': ('mkdir -p /opt/usr/share/frame-tv-root; '
                     'ln -s OUT/canary /opt/usr/share/frame-tv-root/original.txt', ['write_original', 'original']),
    'vconf store': ('rm -rf "$FAKE_STATE/vconf"; ln -s OUT "$FAKE_STATE/vconf"',
                    ['reboot', 'set_pref', 'pref', 'remove_pref', 'snapshot']),
    # (snapshot() lists a link below vconf/ as 'link to ...' without following it)
    'vconf memory/': ('ln -s OUT/memory "$FAKE_STATE/vconf/memory"', ['reboot']),
    'systemd store': ('rm -rf "$FAKE_STATE/systemd"; ln -s OUT "$FAKE_STATE/systemd"',
                      ['remove_unit', 'set_unit', 'unit', 'units', 'reboot']),
    'one unit': ('ln -s OUT/x.service "$FAKE_STATE/systemd/x.service"', ['remove_unit', 'set_unit', 'unit', 'reboot']),
    'registry': ('rm -f /opt/dbspace/.pkgmgr_parser.db; ln -s OUT/canary /opt/dbspace/.pkgmgr_parser.db',
                 ['set_app', 'app', 'remove_app']),
    'registry journal': ('ln -s OUT/canary /opt/dbspace/.pkgmgr_parser.db-journal', ['set_app', 'remove_app']),
    'web app db': ('rm -f /opt/dbspace/.webappservice.db; ln -s OUT/canary /opt/dbspace/.webappservice.db',
                   ['set_preload', 'preload']),
    'faults': ('ln -s OUT/canary "$FAKE_STATE/faults"', ['fault', 'clear_faults']),
    'call log': ('rm -f "$FAKE_STATE/calls.log"; ln -s OUT/canary "$FAKE_STATE/calls.log"', ['clear_calls', 'calls']),
    'frame.sh': ('rm -f "$FAKE_TV_SCRIPTS/frame.sh"; ln -s OUT/canary "$FAKE_TV_SCRIPTS/frame.sh"',
                 ['set_list', 'run']),
    'home': ('rm -f "$FAKE_STATE/home"; ln -s OUT/canary "$FAKE_STATE/home"', ['home']),
    '/proc': ('rm -rf /proc/; ln -s OUT "$FAKE_ROOT/proc"', ['set_tv_build', 'reboot']),
    'markers': ('rm -rf /opt/usr/share/systemd/system; ln -s OUT /opt/usr/share/systemd/system',
                ['marker', 'snapshot']),
    'probe log': ('ln -s OUT/canary "$FAKE_STATE/probe.require"; ln -s OUT/canary "$FAKE_STATE/probe-runs"',
                  ['require_probe', 'probe_runs']),
}
HELPER_CALLS = {
    'write_original': lambda tv: tv.write_original('from the harness\n'),
    'put_probe': lambda tv: tv.put_probe(),
    'original': lambda tv: tv.original(),
    'reboot': lambda tv: tv.reboot(),
    'set_pref': lambda tv: tv.set_pref('db/x/y', '1'),
    'pref': lambda tv: tv.pref('db/appfw/home_appid'),
    'remove_pref': lambda tv: tv.remove_pref('db/appfw/home_appid'),
    'snapshot': lambda tv: tv.snapshot(),
    'remove_unit': lambda tv: tv.remove_unit('x.service'),
    'set_unit': lambda tv: tv.set_unit('x.service', 'active', 'enabled'),
    'unit': lambda tv: tv.unit('x.service'),
    'units': lambda tv: tv.units(),
    'set_app': lambda tv: tv.set_app('x', 'true false false'),
    'app': lambda tv: tv.app('x'),
    'remove_app': lambda tv: tv.remove_app('x'),
    'set_preload': lambda tv: tv.set_preload('false'),
    'preload': lambda tv: tv.preload(),
    'fault': lambda tv: tv.fault('vconftool', 'fail'),
    'clear_faults': lambda tv: tv.clear_faults(),
    'clear_calls': lambda tv: tv.clear_calls(),
    'calls': lambda tv: tv.calls(),
    'set_list': lambda tv: tv.set_list('MASKS', ['a.service']),
    'run': lambda tv: tv.run('masks.sh', 'status'),
    'home': lambda tv: tv.home(),
    'set_tv_build': lambda tv: tv.set_tv_build('20991231'),
    'marker': lambda tv: tv.marker('pisa-service'),
    'require_probe': lambda tv: tv.require_probe(),
    'probe_runs': lambda tv: tv.probe_runs(),
    'put_work': lambda tv: tv.put_work('original.txt', 'x'),
    'work_file': lambda tv: tv.work_file('original.txt'),
    'set_local_env': lambda tv: tv.set_local_env(TV_BUILD='1'),
}


def try_helpers(tv, plant, helpers, run_plant):
    planted = run_plant(plant)
    out = {'planted': planted.code, 'plant output': planted.output}
    for name in helpers:
        try:
            HELPER_CALLS[name](tv)
            out[name] = 'RAN'
        except AssertionError as e:
            out[name] = 'refused' if 'is a symlink' in str(e) else 'failed otherwise: %s' % e
        except Exception as e:
            out[name] = 'error: %r' % e
    return out


def deputies():
    """Every helper against every link a TV script (or root.sh) can leave: refused, and the outside untouched."""
    outside = roottv.make_temp('roottv-canary-')
    try:
        roottv.write(os.path.join(outside, 'canary'), 'keep\n')
        for d in ('memory', 'x.service'):
            roottv.write(os.path.join(outside, d, 'keep'), 'keep\n')
        os.chmod(outside, 0o755)
        before = outside_tree(outside)
        out = {}
        for name, (plant, helpers) in DEPUTIES.items():
            tv = roottv.FakeTV()
            try:
                out[name] = try_helpers(tv, plant.replace('OUT', outside), helpers,
                                        lambda cmd: tv.tv('exec', '--command', cmd))
            finally:
                tv.cleanup()
        rs = roottv.FakeRootSh()
        try:
            work, env = rs.work, os.path.join(rs.here, 'root.local.env')
            out['work/ (root.sh side)'] = try_helpers(rs, 'rm -rf %s; ln -s %s %s' % (work, outside, work),
                                                      ['put_work', 'work_file'], rs.sh)
            out['root.local.env'] = try_helpers(rs, 'rm -f %s; ln -s %s/canary %s' % (env, outside, env),
                                                ['set_local_env'], rs.sh)
        finally:
            rs.cleanup()
        return {'helpers': out, 'outside before': before, 'outside after': outside_tree(outside)}
    finally:
        roottv.remove_temp(outside)


def failed_writes():
    """systemctl mask and Probe's set-home fail when their state can't be written, as vconftool does."""
    tv = roottv.FakeTV()
    try:
        ro = '"$FAKE_STATE/systemd/ro.service"'
        out = {'mask': tv.sh('mkdir -p {0} && chmod 500 {0} && systemctl mask --runtime ro.service; rc=$?; '
                             'chmod 700 {0}; exit $rc'.format(ro))}
        tv.put_probe()
        probe = '"$FAKE_ROOT%s/Probe.dll"' % tv.lists['state']
        out['set-home'] = tv.sh('chmod 400 "$FAKE_STATE/home" && "$FAKE_ROOT/usr/bin/dotnet" %s set-home x; rc=$?; '
                                'chmod 600 "$FAKE_STATE/home"; exit $rc' % probe)
        return out
    finally:
        tv.cleanup()


def later_helpers():
    """What AUG-1796 builds on: root_sh() with extra environment, set_local_env, and the Probe.dll hash."""
    rs = roottv.FakeRootSh()
    try:
        out = {'other qt commit': rs.root_sh('check', FAKE_QT_COMMIT='0' * 40)}
        rs.set_local_env(TV_BUILD='20991231', TV_FIRMWARE='T-X 1.0, BT - S')
        out['local env'] = roottv.read(os.path.join(rs.here, 'root.local.env'))
        rs.clear_calls()
        out['apply, other build in root.local.env'] = rs.root_sh('apply')
        out['writes'] = rs.writes()
        tv = roottv.FakeTV()
        try:
            tv.put_probe('probe build A\n')
            tv.write_original('home main sample.smarthub\n')
            tv.require_probe()
            out['recorded run'] = tv.run('home.sh', 'status')
            out['runs'] = tv.probe_runs()
            tv.require_probe(roottv.sha256('probe build B\n'))
            out['required other'] = tv.run('home.sh', 'status')
        finally:
            tv.cleanup()
        return out
    finally:
        rs.cleanup()


def left_running():
    """A TV script, and a plain run, that end but leave a job behind: the job goes with them."""
    tv = roottv.FakeTV()
    try:
        job = '( /bin/sleep 1; mkdir -p %s ) >/dev/null 2>&1 & echo started'
        out = {'tv script': tv.tv('exec', '--command', job % '/opt/zombie-tv'),
               'sh': tv.sh(job % '"$FAKE_ROOT/opt/zombie-sh"')}
        time.sleep(1.5)
        out['made after the end'] = [n for n in ('zombie-tv', 'zombie-sh') if tv._exists(tv.tv_path('/opt/' + n))]
        return out
    finally:
        tv.cleanup()


def timed_out():
    """A TV script that never ends, stopped by a short timeout: tv.py and the TV script's own session both go."""
    tv = roottv.FakeTV()
    try:
        tick = tv.tv_path('/opt/tick')
        try:
            tv.tv('exec', '--command', 'while :; do echo x >> /opt/tick; /bin/sleep 0.02; done', timeout=2)
            error = None
        except AssertionError as e:
            error = str(e)
        size = os.path.getsize(tick) if os.path.exists(tick) else 0
        time.sleep(0.5)
        return {'error': error, 'ticked': size > 0, 'grew after': os.path.getsize(tick) != size}
    finally:
        tv.cleanup()


def fake_basics():
    """The fakes do what they model: -readonly refuses writes, vconftool stores, systemctl start obeys its marker."""
    tv = roottv.FakeTV()
    try:
        app = tv.lists['apps'][0]
        out = {'app before': tv.app(app)}
        out['readonly write'] = tv.sh('sqlite3 -readonly "$FAKE_ROOT%s" "UPDATE package_app_info SET app_disable='
                                      '\'true\';"' % tv.lists['registry'])
        out['app after'] = tv.app(app)
        out['set'] = tv.sh('vconftool set -t int db/test/number 41 && vconftool set -t int db/test/number 42')
        out['get'] = tv.sh('vconftool get db/test/number')
        out['stored'] = tv.pref('db/test/number')
        out['not an int'] = tv.sh('vconftool set -t int db/test/number x')
        out['other type without -f'] = tv.sh('vconftool set -t string db/test/number y')
        out['kept'] = tv.pref('db/test/number')
        unit, marker = tv.lists['stops'][0]
        path = tv.tv_path('%s/%s' % (tv.lists['markers'], marker))
        tv.set_unit(unit, 'inactive', 'enabled')
        out['start, no marker'] = (tv.sh('systemctl start %s' % unit).code, tv.unit(unit))
        tv.set_unit(unit, 'inactive', 'enabled')
        roottv.write(path, '')
        out['start, marker'] = (tv.sh('systemctl start %s' % unit).code, tv.unit(unit))
        os.remove(path)
        masked = tv.lists['masks'][0]
        tv.sh('systemctl mask --runtime %s && systemctl stop %s' % (masked, masked))
        out['start, masked'] = (tv.sh('systemctl start %s' % masked).code, tv.unit(masked))
        return out
    finally:
        tv.cleanup()


def helpers():
    """The helpers later tests build on: set_list, write_original, reboot, remove_unit, a snapshot of everything."""
    tv = roottv.FakeTV()
    try:
        out = {}
        first = tv.lists['masks'][0]
        tv.set_list('MASKS', [first])
        out['masks'] = tv.lists['masks']
        out['mask apply'] = tv.run('masks.sh', 'apply')
        out['units after apply'] = {u: tv.unit(u) for u in tv.units()}
        stop_unit, marker = tv.lists['stops'][0]
        roottv.write(tv.tv_path('%s/%s' % (tv.lists['markers'], marker)), '')
        tv.set_pref('memory/test/volatile', '1', 'int')
        tv.reboot()
        out['after reboot'] = {u: tv.unit(u) for u in tv.units()}
        out['memory key after reboot'] = tv.pref('memory/test/volatile')
        tv.remove_unit(first)
        out['removed unit'] = tv.sh('systemctl is-enabled %s' % first)
        tv.put_probe()
        tv.write_original('home main sample.other\n')
        out['original'] = tv.original()
        out['original mode'] = oct(os.stat(tv.tv_path(tv.lists['state'] + '/original.txt')).st_mode & 0o777)
        out['home status'] = tv.run('home.sh', 'status')
        before = tv.snapshot()
        tv.set_app(roottv.OTHER_APPS[0], 'true false false')
        roottv.write(tv.tv_path('/opt/stray-file'), 'x')
        tv.set_pref('db/not/in/a/list', 'x')
        out['snapshot sees'] = sorted(k for k in before if before[k] != tv.snapshot()[k])
        return out
    finally:
        tv.cleanup()


FAULTS = {
    # A preference that can't be written.
    'vconftool fail': ('home.sh', 'apply', 'vconftool', 'fail', 'set * db/appfw/home_appid *'),
    # Written, then reported as failed.
    'vconftool fail-after': ('home.sh', 'apply', 'vconftool', 'fail-after', 'set * db/appfw/home_appid *'),
    # Only the second mask.
    'systemctl nth': ('masks.sh', 'apply', 'systemctl', 'fail', 'mask *', '2'),
    # Probe answers with junk, then with nothing.
    'dotnet garbage': ('originals.sh', None, 'dotnet', 'garbage'),
    'dotnet empty': ('originals.sh', None, 'dotnet', 'empty'),
    # Interrupted between Probe's set-home and the vconf key.
    'vconftool kill': ('home.sh', 'apply', 'vconftool', 'kill', 'set * db/appfw/home_appid *'),
    # One app's registry row reads as junk.
    'sqlite3 garbage': ('privacy.sh', 'status', 'sqlite3', 'garbage', '*app_id=?com.samsung.tv.acr?*'),
}

RUNS = {}


def setUpModule():
    roottv.require_tools()   # sqlite3, dash and the sandbox, or every test here fails
    for shell in SHELLS:
        RUNS['cycle ' + shell] = roottv.background(tv_cycle, shell)
    RUNS['cycle bool words'] = roottv.background(tv_cycle, '/bin/sh', True)
    for fn in (escapes, timed_out, left_running, fake_basics, helpers, deputies, failed_writes, later_helpers):
        RUNS[fn.__name__] = roottv.background(fn)
    if roottv.sandbox([tempfile.gettempdir()]):   # [] only on GitHub Actions, where nothing is contained
        RUNS['sandbox_escapes'] = roottv.background(sandbox_escapes)
    RUNS['root.sh apply restore'] = roottv.background(root_sh_apply_restore)
    RUNS['root.sh check status'] = roottv.background(root_sh_check_status)
    RUNS['root.sh other build'] = roottv.background(root_sh_other_build)
    RUNS['root.sh tv fault'] = roottv.background(root_sh_with_tv_fault)
    RUNS['root.sh killed'] = roottv.background(root_sh_killed)
    for name, (script, action, *fault) in FAULTS.items():
        RUNS[name] = roottv.background(with_fault, script, action, *fault)


def tearDownModule():
    concurrent.futures.wait(list(RUNS.values()))
    left = roottv.leftovers()
    if left:
        raise AssertionError('roottv-* folders left behind: %s' % left)


def run(name):
    return RUNS[name].result()


class TVScripts:
    shell = None

    @classmethod
    def setUpClass(cls):
        cls.r = run('cycle ' + cls.shell)
        cls.l = cls.r['lists']

    def ok(self, key):
        result = self.r[key]
        self.assertEqual(result.code, 0, '%s under %s:\n%s' % (key, self.shell, result.output))
        return result.output

    def test_originals_records_every_value_once(self):
        out = self.ok('originals')
        self.assertIn('Recorded the original values', out)
        lines = self.r['original'].splitlines()
        initial = self.r['initial']
        for app in self.l['apps']:
            self.assertIn('app %s %s' % (app, initial['apps'][app]), lines)
        for key, type_, _ in self.l['prefs']:   # as vconftool shows it: bools as True/False on the tested Frame
            value = initial['prefs'][key]
            self.assertIn('pref %s %s' % (key, {'1': 'True', '0': 'False'}[value] if type_ == 'bool' else value), lines)
        self.assertIn('preload - true', lines)
        for unit, marker in self.l['stops']:
            self.assertIn('stop %s %s absent active' % (unit, marker), lines)
        self.assertIn('home main ' + roottv.HOME_MAIN, lines)
        for key, value in roottv.HOME_VALUES.items():
            self.assertIn('home %s %s' % (key, value), lines)
        self.assertEqual(len(lines), len(self.l['apps']) + len(self.l['prefs']) + 1 + len(self.l['stops']) + 1 +
                         len(self.l['home_keys']))
        self.assertIn('already recorded', self.ok('originals again'))
        self.assertEqual(self.r['original again'], self.r['original'])

    def test_apply_turns_everything_off(self):
        for script in ('privacy.sh', 'home.sh', 'masks.sh'):
            self.assertIn('OK: %s apply' % script[:-3], self.ok(script + ' apply'))
        applied = self.r['applied']
        for app in self.l['apps']:
            self.assertEqual(applied['apps'][app], 'true false false', app)
        for app in [self.l['frame_tv']] + list(roottv.OTHER_APPS):
            self.assertEqual(applied['apps'][app], self.r['initial']['apps'][app], app)
        self.assertEqual(applied['prefs'], {k: off for k, _, off in self.l['prefs']})
        self.assertEqual(applied['preload'], 'false')
        self.assertEqual(set(applied['markers'].values()), {True})
        for unit, _ in self.l['stops']:
            self.assertEqual(applied['units'][unit], ('inactive', 'enabled'), unit)
        for unit in self.l['masks']:
            self.assertEqual(applied['units'][unit], ('inactive', 'masked-runtime'), unit)
        self.assertEqual(applied['home main'], self.l['frame_tv'])
        self.assertEqual(applied['home keys'], {k: self.l['frame_tv'] for k in self.l['home_keys']})

    def test_status_reads_and_changes_nothing(self):
        for script in ('privacy.sh', 'home.sh', 'masks.sh'):
            self.assertIn('OK: %s status' % script[:-3], self.ok(script + ' status'))
        self.assertIn('apps: %d off, 0 as originally' % len(self.l['apps']), self.r['privacy.sh status'].out)
        self.assertEqual(self.r['status writes'], [])
        self.assertEqual(self.r['after status'], self.r['applied'])

    def test_restore_puts_every_value_back(self):
        for script in ('masks.sh', 'home.sh', 'privacy.sh'):
            self.assertIn('OK: %s restore' % script[:-3], self.ok(script + ' restore'))
        restored, initial = self.r['restored'], self.r['initial']
        for part in initial:
            self.assertEqual(restored[part], initial[part], part)


class TVScriptsSh(TVScripts, unittest.TestCase):
    shell = '/bin/sh'


class TVScriptsDash(TVScripts, unittest.TestCase):
    shell = roottv.DASH or 'dash'


class BoolWords(unittest.TestCase):
    def test_restore_turns_true_and_false_back_into_1_and_0(self):
        r = run('cycle bool words')
        bools = [k for k, t, _ in r['lists']['prefs'] if t == 'bool']
        lines = r['original'].splitlines()
        self.assertIn('pref %s False' % bools[0], lines)
        for key in bools[1:]:
            self.assertIn('pref %s True' % key, lines)
        self.assertEqual(r['privacy.sh restore'].code, 0, r['privacy.sh restore'].output)
        sets = [c for c in r['restore calls'] if c[:4] == ('vconftool', 'set', '-f', '-t') and c[4] == 'bool']
        self.assertEqual(sorted(c[5:] for c in sets), sorted([(bools[0], '0')] + [(k, '1') for k in bools[1:]]))
        self.assertEqual(r['restored'], r['initial'])


class RootSh(unittest.TestCase):
    def assertOk(self, result, what):
        self.assertEqual(result.code, 0, '%s:\n%s' % (what, result.output))

    def test_apply_then_restore_end_to_end(self):
        r = run('root.sh apply restore')
        self.assertOk(r['apply'], 'apply')
        calls = r['apply calls']
        self.assertEqual(calls[0], ('command', 'cat /proc/target_version'))   # the build first
        self.assertTrue(calls[2][1].startswith('snapshot.sh frametv-'), calls)
        self.assertEqual([c[1] for c in calls if c[0] == 'push'][0].split()[-1], 'Probe.dll')
        self.assertEqual([c[1] for c in calls if c[0] == 'exec' and not c[1].startswith('snapshot.sh')],
                         ['originals.sh', 'privacy.sh apply', 'home.sh apply', 'masks.sh apply'])
        self.assertTrue(r['original'] and r['mac copy'] == r['original'])
        self.assertEqual(r['applied']['home main'], 'FrameTVapp.FrameTV')
        self.assertOk(r['restore'], 'restore')
        # All three steps, in any order (the order may change).
        self.assertCountEqual([c[1] for c in r['restore calls'] if c[0] == 'exec'],
                              ['masks.sh restore', 'home.sh restore', 'privacy.sh restore'])
        for part in r['initial']:
            self.assertEqual(r['restored'][part], r['initial'][part], part)
        self.assertEqual(r['sdb'][-1][1:], ('kill-server',))   # lets go of the TV

    def test_check_and_status_change_nothing(self):
        r = run('root.sh check status')
        self.assertOk(r['check'], 'check')
        self.assertIn('Root is ready.', r['check'].out)
        self.assertEqual(r['check writes'], [])
        self.assertOk(r['status'], 'status')
        for line in ('OK: privacy status', 'OK: home status', 'OK: masks status'):
            self.assertIn(line, r['status'].output)
        self.assertEqual(r['status writes'], [])
        self.assertFalse(r['status changed'])

    def test_apply_on_another_build_writes_nothing(self):
        r = run('root.sh other build')
        self.assertNotEqual(r['apply'].code, 0)
        self.assertIn('no longer on build', r['apply'].err)
        self.assertEqual(r['writes'], [])
        self.assertEqual(r['calls'], [('command', 'cat /proc/target_version')])
        self.assertNotEqual(r['restore'].code, 0)
        self.assertIn('no longer on build', r['restore'].err)
        self.assertEqual(r['restore writes'], [])
        self.assertEqual(r['restore calls'], [('command', 'cat /proc/target_version')])


class Harness(unittest.TestCase):
    def test_tv_paths_are_redirected_into_the_fake_tv(self):
        tv = roottv.FakeTV()
        self.addCleanup(tv.cleanup)
        text = (roottv.read(os.path.join(roottv.TOOLS_ROOT, 'tv', 'frame.sh')) +
                '"/opt/x" a:/proc/y /usr/bin/dotnet; cd /home/owner/z; echo /usr/bin/dotnetx /x/opt/y\n')
        out = subprocess.run(['sed', '-E', '-f', os.path.join(tv.state, 'redirect.sed')], input=text, text=True,
                             capture_output=True, check=True).stdout
        self.assertEqual(out.replace(tv.root, ''), text)   # only the fake TV's folder is added
        unmoved = re.findall(r'(?<!%s)(/opt/|/proc/|/home/owner/|/usr/bin/dotnet\b)' % re.escape(tv.root), out)
        self.assertEqual(unmoved, ['/opt/'])   # /x/opt/y is not a TV path (nor /usr/bin/dotnetx)
        self.assertIn('STATE=%s/opt/usr/share/frame-tv-root' % tv.root, out)
        self.assertIn('"%s/opt/x" a:%s/proc/y %s/usr/bin/dotnet' % (tv.root, tv.root, tv.root), out)

    def test_a_fake_refuses_paths_outside_the_fake_tv(self):
        tv = roottv.FakeTV()
        self.addCleanup(tv.cleanup)
        r = tv.sh('sqlite3 -readonly /opt/dbspace/.pkgmgr_parser.db "SELECT 1;"')
        self.assertEqual(r.code, 99, r.err)
        self.assertIn('outside the fake TV', r.err)

    def test_fail_is_reported(self):
        r = run('vconftool fail')
        self.assertEqual(r['result'].code, 1)
        self.assertIn('NOT OK: home apply', r['result'].err)
        i = r['calls'].index(('!fault', 'vconftool', 'fail'))
        self.assertEqual(r['calls'][i - 1], ('vconftool', 'set', '-f', '-t', 'string', 'db/appfw/home_appid',
                                             'FrameTVapp.FrameTV'))
        self.assertEqual(r['state']['home keys']['db/appfw/home_appid'], 'sample.smarthub')   # not written

    def test_fail_after_writes_then_fails(self):
        r = run('vconftool fail-after')
        self.assertIn('NOT OK: home apply', r['result'].err)
        self.assertEqual(r['state']['home keys']['db/appfw/home_appid'], 'FrameTVapp.FrameTV')

    def test_nth_hits_only_that_call(self):
        r = run('systemctl nth')
        self.assertEqual(r['result'].code, 1)
        lists = roottv.frame_lists()
        self.assertIn('mask failed: %s' % lists['masks'][1], r['result'].err)
        self.assertEqual(r['result'].err.count('mask failed'), 1)
        self.assertEqual(r['state']['units'][lists['masks'][1]], ('inactive', 'enabled'))
        self.assertEqual(r['state']['units'][lists['masks'][0]], ('inactive', 'masked-runtime'))

    def test_garbage_and_empty_reach_the_script(self):
        for name in ('dotnet garbage', 'dotnet empty'):
            r = run(name)
            self.assertEqual(r['result'].code, 1, name)
            self.assertIn('Could not read the Home values', r['result'].err, name)
            self.assertIsNone(r['original'], name)

    def test_kill_interrupts_the_tv_script(self):
        r = run('vconftool kill')
        self.assertEqual(r['result'].code, 255)
        self.assertIn('interrupted', r['result'].err)
        self.assertNotIn('OK: home', r['result'].output)
        self.assertEqual(r['state']['home main'], 'FrameTVapp.FrameTV')   # set-home ran before it
        self.assertEqual(r['state']['home keys']['db/appfw/home_appid'], 'sample.smarthub')
        self.assertEqual(r['calls'][-1], ('!fault', 'vconftool', 'kill'))   # nothing ran after it

    def test_a_match_can_pick_one_app(self):
        r = run('sqlite3 garbage')
        self.assertEqual(r['result'].code, 1)
        self.assertIn('changed by someone else: com.samsung.tv.acr(garbage', r['result'].out)
        self.assertEqual(sum(1 for c in r['calls'] if c[0] == '!fault'), 1)

    def test_a_tv_fault_reaches_root_sh(self):
        r = run('root.sh tv fault')
        self.assertNotEqual(r['restore'].code, 0)
        self.assertIn(('!fault', 'tv', 'fail'), r['calls'])

    def test_kill_interrupts_root_sh(self):
        r = run('root.sh killed')
        self.assertEqual(r['apply'].code, -9)
        self.assertEqual(r['calls'][-1], ('exec', 'privacy.sh apply'))
        self.assertEqual(r['state']['preload'], 'true')   # privacy.sh never ran


class Containment(unittest.TestCase):
    def test_fakes_and_tv_py_refuse_paths_out_of_the_fake_tv(self):
        r = run('escapes')
        for name, result in r['tries'].items():
            with self.subTest(name):
                self.assertEqual(result.code, 99, result.output)
                self.assertIn('refusing', result.err)
        self.assertEqual(r['left'], [])

    def test_fakes_refuse_an_environment_that_points_at_the_mac(self):
        for name, result in run('escapes')['bad env'].items():
            with self.subTest(name):
                self.assertEqual(result.code, 99, result.output)

    def test_the_sandbox_stops_what_the_checks_cannot_see(self):
        if 'sandbox_escapes' not in RUNS:
            if os.environ.get('GITHUB_ACTIONS') != 'true':
                self.fail('no sandbox, and not on GitHub Actions')
            self.skipTest('no sandbox on GitHub Actions')
        r = run('sandbox_escapes')
        self.assertEqual(r['canary'], 'keep\n')
        self.assertEqual(r['canary folder'], ['canary'])
        for name in ('script', 'command rm', 'command write', 'command cd ..', 'tv.py alone'):
            self.assertIn('Operation not permitted', r[name].err, name)
        self.assertEqual(r['command /opt/..'].code, 99)   # refused before the sandbox
        self.assertIn('PermissionError', r['network'].err)
        for path, result in r['secrets'].items():
            self.assertNotEqual(result.code, 0, path)
            self.assertRegex(result.err, 'Operation not permitted|No such file', path)

    def test_helpers_refuse_links_a_tv_script_left(self):
        r = run('deputies')
        for attack, results in r['helpers'].items():
            with self.subTest(attack):
                results = dict(results)
                planted, output = results.pop('planted'), results.pop('plant output')
                self.assertEqual(planted, 0, output)
                self.assertEqual(set(results.values()), {'refused'}, results)
        self.assertEqual(r['outside after'], r['outside before'])

    def test_a_run_that_ends_leaves_nothing_running(self):
        r = run('left_running')
        for name in ('tv script', 'sh'):
            self.assertEqual(r[name].code, 0, r[name].output)
            self.assertEqual(r[name].out, 'started\n')
        self.assertEqual(r['made after the end'], [])

    def test_a_timeout_kills_everything_the_run_started(self):
        r = run('timed_out')
        self.assertIn('timed out after 2 s', r['error'])
        self.assertTrue(r['ticked'])
        self.assertFalse(r['grew after'])

    def test_no_sandbox_fails_loudly(self):
        d = tempfile.gettempdir()
        fp = roottv.fakeproc
        with self.assertRaisesRegex(fp.Uncontained, 'is missing'):
            fp.sandbox_argv([d], platform='darwin', environ={'GITHUB_ACTIONS': 'true'}, exe='/nonexistent/sandbox')
        with self.assertRaisesRegex(fp.Uncontained, 'no sandbox on linux'):
            fp.sandbox_argv([d], platform='linux', environ={})
        fp._warned[:] = []
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(fp.sandbox_argv([d], platform='linux', environ={'GITHUB_ACTIONS': 'true'}), [])
        self.assertIn('UNCONTAINED', err.getvalue())

    def test_remove_temp_removes_only_its_own_folders(self):
        tv = roottv.FakeTV()
        self.addCleanup(tv.cleanup)
        tmp = os.path.realpath(tempfile.gettempdir())
        # Never the temp folder itself here: a broken guard would empty it.
        for path in (os.path.join(tmp, 'roottv-not-made-here'), tv.root, tv.dir + '/tv/..', tv.dir + '/'):
            with self.assertRaises(AssertionError, msg=path):
                roottv.remove_temp(path)
        self.assertTrue(os.path.isdir(tv.root))


class FakeBasics(unittest.TestCase):
    def test_a_state_write_that_fails_is_a_failure(self):
        r = run('failed_writes')
        self.assertNotEqual(r['mask'].code, 0, r['mask'].output)
        self.assertNotEqual(r['set-home'].code, 0, r['set-home'].output)

    def test_sqlite3_readonly_refuses_writes(self):
        r = run('fake_basics')
        self.assertNotEqual(r['readonly write'].code, 0)
        self.assertEqual(r['app after'], r['app before'])

    def test_vconftool_set_stores_overwrites_and_checks(self):
        r = run('fake_basics')
        self.assertEqual(r['set'].code, 0, r['set'].output)
        self.assertEqual(r['get'].out, 'db/test/number, value = 42 (Integer)\n')   # the tested Frame's form
        self.assertEqual(r['stored'], '42')
        self.assertNotEqual(r['not an int'].code, 0)
        self.assertNotEqual(r['other type without -f'].code, 0)
        self.assertEqual(r['kept'], '42')

    def test_systemctl_start_obeys_the_marker_and_the_mask(self):
        r = run('fake_basics')
        self.assertEqual(r['start, no marker'], (0, ('active', 'enabled')))
        self.assertEqual(r['start, marker'], (0, ('inactive', 'enabled')))
        self.assertEqual(r['start, masked'], (1, ('inactive', 'masked-runtime')))


class Helpers(unittest.TestCase):
    def test_set_list_changes_what_the_scripts_see(self):
        r = run('helpers')
        self.assertEqual(len(r['masks']), 1)
        self.assertEqual(r['mask apply'].code, 0, r['mask apply'].output)
        masked = [u for u, state in r['units after apply'].items() if state == ('inactive', 'masked-runtime')]
        self.assertEqual(masked, r['masks'])

    def test_reboot_clears_runtime_masks_and_follows_markers(self):
        r = run('helpers')
        lists = roottv.frame_lists()
        after = r['after reboot']
        self.assertEqual(after[r['masks'][0]], ('active', 'enabled'))
        self.assertEqual(after[lists['stops'][0][0]], ('inactive', 'enabled'))   # its marker is there
        self.assertEqual(after[lists['stops'][1][0]], ('active', 'enabled'))
        self.assertIsNone(r['memory key after reboot'])

    def test_remove_unit_and_write_original(self):
        r = run('helpers')
        self.assertNotEqual(r['removed unit'].code, 0)
        self.assertEqual(r['original'], 'home main sample.other\n')
        self.assertEqual(r['original mode'], '0o600')
        self.assertIn('home main operation', r['home status'].out)   # it read the original we wrote

    def test_snapshot_sees_beyond_the_lists(self):
        self.assertEqual(run('helpers')['snapshot sees'], ['apps', 'files', 'registry', 'vconf'])

    def test_root_sh_environment_local_env_and_probe_hash(self):
        r = run('later_helpers')
        self.assertNotEqual(r['other qt commit'].code, 0)
        self.assertIn('is not at the pinned commit', r['other qt commit'].err)
        self.assertIn("TV_BUILD=20991231\n", r['local env'])
        self.assertIn("TV_FIRMWARE='T-X 1.0, BT - S'\n", r['local env'])
        self.assertIn('no longer on build 20991231', r['apply, other build in root.local.env'].err)
        self.assertEqual(r['writes'], [])
        self.assertEqual(r['recorded run'].code, 0, r['recorded run'].output)
        self.assertEqual(set(r['runs']), {roottv.sha256('probe build A\n')})
        # home.sh status reports what Probe said; with the wrong Probe.dll that is nothing
        self.assertIn('not the expected Probe.dll', r['required other'].err)
        self.assertIn('home main operation: \n', r['required other'].out)

    def test_root_sh_copy_helpers(self):
        rs = roottv.FakeRootSh()
        self.addCleanup(rs.cleanup)
        rs.put_work('original.txt', 'app x true false false\n')
        self.assertEqual(rs.work_file('original.txt'), 'app x true false false\n')
        self.assertIsNone(rs.work_file('missing.txt'))
        with self.assertRaises(AssertionError):
            rs.put_work('../escaped', 'x')
        rs.set_list('HOME_KEYS', ['db/appfw/home_appid'])
        self.assertIn("HOME_KEYS='db/appfw/home_appid'", roottv.read(os.path.join(rs.here, 'tv', 'frame.sh')))


if __name__ == '__main__':
    unittest.main()
