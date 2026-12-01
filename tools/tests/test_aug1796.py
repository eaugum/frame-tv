"""root.sh checks the firmware, and what runs as root is what was built (tools/root/, on the fake TV of roottv.py).

1. TV_BUILD is eight digits, and the build in /proc/target_version (the eight digits after "RELEASE_", found once) has
   to be exactly it, or apply and restore stop before they write. Undo on another build only with
   `restore --build YYYYMMDD` naming the build the TV reports; apply has no such way.
2. The built files (quiet-tizen's payload, the profile, Probe) are built again when what they were built from changes:
   the pinned commits, the runtime-check patch, .NET, the model, the firmware, Probe's sources, or Probe itself on the
   Mac since it was built.
3. Probe.dll and its runtimeconfig are checked with sha256 on the TV: in the upload folder before they are copied, in
   the root folder after, and before every run; they end up 600 in the 700 folder. Without sha256sum nothing runs.

The runs start side by side when the module loads, as in test_root_harness.py.
"""
import concurrent.futures
import json
import os
import re
import stat
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import roottv  # noqa: E402

L = roottv.frame_lists()
FRAME_TV = L['frame_tv']
BUILD = roottv.example_build()
OTHER = '20260301'   # a firmware update
UPLOADS = '/home/owner/share/tmp/sdk_tools/quiet-tizen'
STAMP = 'build-stamp.txt'   # in work/: what the built files were built from
LASTING = ('registry', 'was', 'vconf', 'marker files', 'home main', 'files')
TARGET = ('command', 'cat /proc/target_version')
# What reaches the TV before the build check: check asks doctor and root-check first.
BEFORE_BUILD = {'check': [('doctor', ''), ('root-check', ''), TARGET]}


def fails_closed(rs, *args):
    """root.sh ARGS: its result, every call to the TV (tv, sdb, nc), what it wrote and whether the TV changed."""
    before = rs.snapshot()
    rs.clear_calls()
    r = rs.root_sh(*args)
    return {'result': r, 'tv calls': rs.tv_calls(), 'reached the TV': [c for c in rs.calls() if c[0] in
                                                                       ('tv', 'sdb', 'nc')],
            'writes': rs.writes(), 'changed': rs.snapshot() != before}


# 1. The firmware build

BAD_TV_BUILD = ('', '2026', '2026010', '202601011', '2026010a', 'RELEASE_' + BUILD, ' ' + BUILD)


def bad_tv_build(value):
    rs = roottv.FakeRootSh()
    try:
        rs.set_local_env(TV_BUILD=value)
        return {action: fails_closed(rs, *action.split()) for action in
                ('check', 'apply', 'restore', 'restore --build ' + BUILD)}
    finally:
        rs.cleanup()


def other_build():
    """Applied on the tested build, then the TV updates to another."""
    rs = roottv.FakeRootSh()
    try:
        out = {'initial': rs.snapshot(), 'first apply': rs.root_sh('apply')}
        rs.set_tv_build(OTHER)
        for action in ('apply', 'apply --build ' + OTHER, 'restore', 'restore --build 20260302',
                       'restore --build 2026030', 'restore --build', 'restore --build %s extra' % OTHER,
                       'restore --other ' + OTHER, 'check'):
            out[action] = fails_closed(rs, *action.split())
        rs.clear_calls()
        out['restore --build ' + OTHER] = rs.root_sh('restore', '--build', OTHER)
        out['restored'] = rs.snapshot()
        return out
    finally:
        rs.cleanup()


GARBLED = {
    'empty': '',
    'no build': 'garbage\n',
    'seven digits': 'T-PTMDEUC_RELEASE_%s_SAMPLE\n' % BUILD[:7],
    'nine digits': 'T-PTMDEUC_RELEASE_%s1_SAMPLE\n' % BUILD,
    'the date without RELEASE_': 'T-PTMDEUC-%s-SAMPLE\n' % BUILD,
    'twice': 'T-PTMDEUC_RELEASE_%s_SAMPLE\nT-PTMDEUC_RELEASE_%s_SAMPLE\n' % (BUILD, BUILD),
    'two builds': 'T-PTMDEUC_RELEASE_%s_SAMPLE RELEASE_%s\n' % (OTHER, BUILD),
    'RELEASE_ without digits, then the date': 'T-PTMDEUC_RELEASE_X%s\n' % BUILD,
}
GOOD = {'at the end': 'T-PTMDEUC_RELEASE_%s\n' % BUILD, 'alone, no newline': 'RELEASE_%s' % BUILD}


def target_version(text):
    rs = roottv.FakeRootSh()
    try:
        rs.set_target_version(text)
        return {action: fails_closed(rs, *action.split()) for action in
                ('check', 'apply', 'restore --build ' + BUILD)}
    finally:
        rs.cleanup()


# 2. Built files follow what they are built from

def changed_after_build(rs, what):
    if what == 'QT_COMMIT':
        rs.set_pin('QT_COMMIT', 'a' * 40)
    elif what == 'FP_COMMIT':
        rs.set_pin('FP_COMMIT', 'b' * 40)
    elif what == 'TV_MODEL':
        rs.set_local_env(TV_MODEL='TQ65LS03BGUXXC')
    elif what == 'TV_FIRMWARE':
        rs.set_local_env(TV_FIRMWARE='T-PTMDEUC-1800.0, BT - S')
    elif what == 'runtime-check.patch':
        path = os.path.join(rs.here, 'runtime-check.patch')
        rs._write(path, rs._read(path) + ' \n')
    elif what == 'DOTNET_VERSION':
        path = os.path.join(rs.here, 'root.sh')
        text, n = re.subn(r'(?m)^DOTNET_VERSION=.*$', 'DOTNET_VERSION=6.0.429', rs._read(path))
        assert n == 1
        rs._write(path, text)
    elif what == 'Probe.cs':
        rs.put_qt('launcher/probe/Probe.cs', 'class Probe { static int changed; }\n')
    elif what == 'Probe.csproj':
        rs.put_qt('launcher/probe/Probe.csproj', rs.qt_file('launcher/probe/Probe.csproj') + '\n')
    elif what == 'Probe.dll on the Mac':
        rs.put_work('probe/Probe.dll', 'changed on the Mac after the build\n')
    elif what == 'runtimeconfig on the Mac':
        rs.put_work('probe/Probe.runtimeconfig.json', '{"additionalProbingPaths": ["/tmp"]}\n')
    else:
        assert what == 'nothing', what


def builds(rs):
    return [c for c in rs.calls() if c[0] in ('mac-dotnet', 'qt-build')]


def tv_probe(rs):
    """The TV's Probe files, or None."""
    files = [rs.probe_file(n) for n in ('Probe.dll', 'Probe.runtimeconfig.json')]
    return None if None in files else tuple(f[0] for f in files)


def mac_probe(rs):
    return rs.work_file('probe/Probe.dll'), rs.work_file('probe/Probe.runtimeconfig.json')


def rebuild(what):
    """Built once (an earlier install: files there, no record of what from), then `what` changes, then apply."""
    rs = roottv.FakeRootSh()
    try:
        out = {'first check': rs.root_sh('check'), 'first builds': builds(rs), 'probe 1': mac_probe(rs)}
        rs.clear_calls()
        out['second check'] = rs.root_sh('check')
        out['second builds'] = builds(rs)
        changed_after_build(rs, what)
        rs.clear_calls()
        out['apply'] = rs.root_sh('apply')
        out['apply builds'] = builds(rs)
        out['probe 2'] = mac_probe(rs)
        out['tv probe'] = tv_probe(rs)
        out['profile'] = rs.qt_file('.local/frame-profile.json')
        out['payload'] = rs.qt_file('.local/build/payloads/SamsungTvRootAgent.dll')
        rs.clear_calls()
        out['apply again'] = rs.root_sh('apply')
        out['apply again builds'] = builds(rs)
        return out
    finally:
        rs.cleanup()


def build_fails():
    """A rebuild that fails stops before the TV, and the next run builds again."""
    rs = roottv.FakeRootSh()
    try:
        assert rs.root_sh('check').code == 0
        rs.put_qt('launcher/probe/Probe.cs', 'class Probe { static int changed; }\n')
        rs.fault('mac-dotnet', 'fail')
        out = fails_closed(rs, 'apply')
        out['probe after'] = mac_probe(rs)
        rs.clear_faults()
        rs.clear_calls()
        out['apply again'] = rs.root_sh('apply')
        out['builds again'] = builds(rs)
        out['tv probe'] = tv_probe(rs)
        out['mac probe'] = mac_probe(rs)
        return out
    finally:
        rs.cleanup()


# 3. Probe.dll is checked on the TV

def checked_runs(calls):
    """For each Probe run (dotnet), how many sha256sum calls came since the one before."""
    out, n = [], 0
    for c in calls:
        if c[0] == 'sha256sum':
            n += 1
        elif c[0] == 'dotnet':
            out.append(n)
            n = 0
    return out


def uploads_left(rs):
    return rs._listdir(rs.tv_path(UPLOADS))


def state_files(rs):
    return rs._listdir(rs.tv_path(L['state']))


def apply_modes():
    """Probe as our TV had it: rwxr-xrwx (world-writable), in the 700 folder."""
    rs = roottv.FakeRootSh()
    try:
        rs.put_probe('fake Probe from an earlier apply\n', mode=0o757)
        rs.require_probe()
        out = {'before': [rs.probe_file(n)[1] for n in ('Probe.dll', 'Probe.runtimeconfig.json')]}
        out['apply'] = rs.root_sh('apply')
        out['modes'] = {n: rs.probe_file(n)[1] for n in ('Probe.dll', 'Probe.runtimeconfig.json', 'original.txt')}
        out['folder mode'] = stat.S_IMODE(os.lstat(rs.tv_path(L['state'])).st_mode)
        out['tv probe'] = tv_probe(rs)
        out['mac probe'] = mac_probe(rs)
        out['runs'] = rs.probe_runs()
        out['checked runs'] = checked_runs(rs.calls())
        out['uploads left'] = uploads_left(rs)
        out['state files'] = state_files(rs)
        return out
    finally:
        rs.cleanup()


def swapped(how, name):
    """Someone on the TV swaps an uploaded file: right after the push (how='upload'), or after root checked it in the
    upload folder and before the copy (how='after check')."""
    rs = roottv.FakeRootSh()
    try:
        rs.require_probe()
        out = {'initial': rs.snapshot()}
        if how == 'upload':
            rs.swap_upload(name, 'swapped by someone on the TV\n')
        else:
            rs.swap_after_checksum('%s/%s' % (UPLOADS, name), 'swapped by someone on the TV\n')
        out.update(fails_closed(rs, 'apply'))
        out['swapped'] = [c for c in rs.calls() if c[0] == '!swap']
        out['runs'] = rs.probe_runs()
        out['tv files'] = {n: rs.probe_file(n) for n in ('Probe.dll', 'Probe.runtimeconfig.json')}
        out['uploads left'] = uploads_left(rs)
        out['state files'] = state_files(rs)
        return out
    finally:
        rs.cleanup()


def changed_later(name):
    """Applied; then a file in the root folder changes. Every Probe run refuses it, until apply or restore puts the
    built one back."""
    rs = roottv.FakeRootSh()
    try:
        out = {'initial': rs.snapshot(), 'apply': rs.root_sh('apply')}
        good = roottv.sha256(rs.work_file('probe/Probe.dll'))
        rs.require_probe()
        rs.set_probe_file(name, 'changed later on the TV\n')
        rs.clear_calls()
        out['status'] = rs.root_sh('status')
        for script, action in (('home.sh', 'status'), ('home.sh', 'apply'), ('home.sh', 'restore')):
            out[script + ' ' + action] = rs.run(script, action)
        out['runs'] = rs.probe_runs()
        out['writes'] = rs.writes()
        rs.clear_calls()
        out['restore'] = rs.root_sh('restore')
        out['restored'] = rs.snapshot()
        out['runs after restore'] = rs.probe_runs()[len(out['runs']):]
        out['good'] = good
        out['tv probe'] = tv_probe(rs)
        out['mac probe'] = mac_probe(rs)
        return out
    finally:
        rs.cleanup()


def originals_changed_probe():
    """The first record, with a Probe.dll that isn't the one sent: nothing recorded, and it never ran."""
    tv = roottv.FakeTV()
    try:
        tv.put_probe()
        tv.require_probe()
        tv.set_probe_file('Probe.dll', 'changed later on the TV\n')
        return {'result': tv.run('originals.sh'), 'original': tv.original(), 'runs': tv.probe_runs()}
    finally:
        tv.cleanup()


def no_checksum_sent():
    """A TV script without the checksums in front (as an older root.sh sent it): Probe doesn't run."""
    tv = roottv.FakeTV()
    try:
        tv.put_probe()
        tv.write_original('home main sample.smarthub\n')
        tv.require_probe()
        tv.probe_sums = None
        return {'result': tv.run('home.sh', 'status'), 'runs': tv.probe_runs()}
    finally:
        tv.cleanup()


def no_sha256sum():
    rs = roottv.FakeRootSh()
    try:
        out = {'initial': rs.snapshot()}
        rs.require_probe()
        rs.no_sha256sum()
        out['apply'] = fails_closed(rs, 'apply')
        out['tv files'] = {n: rs.probe_file(n) for n in ('Probe.dll', 'Probe.runtimeconfig.json')}
        out['runs'] = rs.probe_runs()
        out['uploads left'] = uploads_left(rs)
        return out
    finally:
        rs.cleanup()


def no_sha256sum_restore():
    """Applied with sha256sum there; then it's gone: restore puts back all it can without Probe."""
    rs = roottv.FakeRootSh()
    try:
        out = {'initial': rs.snapshot(), 'apply': rs.root_sh('apply')}
        rs.require_probe()
        rs.no_sha256sum()
        rs.clear_calls()
        out['restore'] = rs.root_sh('restore')
        out['restored'] = rs.snapshot()
        out['runs'] = rs.probe_runs()
        out['home.sh status'] = rs.run('home.sh', 'status')
        return out
    finally:
        rs.cleanup()


def old_install_restore():
    """An install from before: the TV's Probe as the old probe_on_tv left it (rwxr-xrwx), and no record on the Mac of
    what was built. Undo still works."""
    rs = roottv.FakeRootSh()
    try:
        out = {'initial': rs.snapshot(), 'apply': rs.root_sh('apply')}
        rs.put_probe('Probe from an earlier version\n', mode=0o757)
        if rs.work_file(STAMP) is not None:
            rs._remove(os.path.join(rs.work, STAMP))
        rs.require_probe()
        rs.clear_calls()
        out['restore'] = rs.root_sh('restore')
        out['builds'] = builds(rs)
        out['restored'] = rs.snapshot()
        out['runs'] = rs.probe_runs()
        out['tv probe'] = tv_probe(rs)
        out['mac probe'] = mac_probe(rs)
        out['modes'] = [rs.probe_file(n)[1] for n in ('Probe.dll', 'Probe.runtimeconfig.json')]
        return out
    finally:
        rs.cleanup()


# 4. The root folder is root's, and sha256sum comes from /usr/bin or /bin

STATE = L['state']


def lying_sha256sum(rs):
    """A sha256sum that prints the built sums whatever it is given, as something planted on PATH could."""
    dll, config = (roottv.sha256(rs.work_file('probe/' + n)) for n in ('Probe.dll', 'Probe.runtimeconfig.json'))
    return ('#!/bin/sh\ncase "${1:-}" in *runtimeconfig*) echo "%s  $1";; *) echo "%s  $1";; esac\n'
            % (config, dll))


def probe_copy(rs):
    """root.sh's copy step, as it sends it, without the sums in front."""
    return re.search(r"(?ms)^PROBE_COPY='(.*?)'$", rs._read(os.path.join(rs.here, 'root.sh'))).group(1)


LYING_LS = '#!/bin/sh\nif [ "$1" = -ldn ]; then echo "drwx------ 2 0 0 64 Jan 1 00:00 $2"; else exec /bin/ls "$@"; fi\n'
LINK = 'mkdir -p /opt/elsewhere && ln -s /opt/elsewhere %s' % STATE
# How the root folder is wrong: (TV command or None, owned by the owner user, a lying ls on PATH, the TV has no ls)
ROOT_FOLDER = {
    'owner': (None, True, False, False),
    'link': (LINK, False, False, False),
    'owner, lying ls on PATH': (None, True, True, False),
    'group-writable': ('chmod 770 %s' % STATE, False, False, False),
    'others-writable': ('chmod 707 %s' % STATE, False, False, False),
    'no ls in /bin or /usr/bin': (None, False, False, True),
}


def root_folder(case, when):
    """The root folder made wrong before the first apply, or after it (then status and home.sh run too)."""
    command, owner, lying_ls, no_ls = ROOT_FOLDER[case]
    rs = roottv.FakeRootSh()
    try:
        out = {'initial': rs.snapshot()}
        if when == 'before apply':
            if command != LINK:
                assert rs.tv('exec', '--command', 'mkdir -m 700 %s' % STATE).code == 0
        else:
            out['first apply'] = rs.root_sh('apply')
            assert out['first apply'].code == 0, out['first apply'].output
            if command == LINK:   # the folder swapped for a link to a copy of it, Probe and all
                command = 'mv %s /opt/elsewhere && ln -s /opt/elsewhere %s' % (STATE, STATE)
        if command:
            assert rs.tv('exec', '--command', command).code == 0
        if owner:
            rs.owned_by_owner(STATE)
        if lying_ls:
            rs.plant_on_path('ls', LYING_LS)
        if no_ls:
            rs.set_tool('ls', None)
        rs.require_probe()
        if when == 'after apply':
            out['home.sh status'] = rs.run('home.sh', 'status')
            out['status'] = fails_closed(rs, 'status')
        out.update(fails_closed(rs, 'apply'))
        out['runs'] = rs.probe_runs()
        out['state files'] = rs._listdir(rs.tv_path('/opt/elsewhere')) if command == LINK else None
        return out
    finally:
        rs.cleanup()


def id_full_path():
    """A lying id on PATH changes nothing; id in /bin is found; with no id in /usr/bin or /bin nothing runs."""
    tv = roottv.FakeTV()
    try:
        tv.plant_on_path('id', '#!/bin/sh\necho 1000\n')
        out = {'lying id on PATH': tv.run('masks.sh', 'status')}
        tv.set_tool('id', '/bin/id')
        out['id in /bin'] = tv.run('masks.sh', 'status')
        tv.set_tool('id', None)
        out['no id'] = tv.run('masks.sh', 'status')
        return out
    finally:
        tv.cleanup()


def planted(case):
    rs = roottv.FakeRootSh()
    try:
        out = {'first apply': rs.root_sh('apply')}
        rs.plant_on_path('sha256sum', lying_sha256sum(rs))
        rs.require_probe()
        if case == 'changed later':
            rs.set_probe_file('Probe.dll', 'changed later on the TV\n')
            out['home.sh status'] = rs.run('home.sh', 'status')
        else:
            rs.swap_upload('Probe.dll', 'swapped by someone on the TV\n')
            out['apply'] = rs.root_sh('apply')
        out['runs'] = rs.probe_runs()
        out['tv probe'] = rs.probe_file('Probe.dll')
        out['planted calls'] = [c for c in rs.calls() if c[0] == 'sha256sum']
        return out
    finally:
        rs.cleanup()


def sha256sum_in_bin():
    rs = roottv.FakeRootSh()
    try:
        rs.set_sha256sum('/bin/sha256sum')
        rs.require_probe()
        return {'apply': rs.root_sh('apply'), 'runs': rs.probe_runs(), 'tv probe': tv_probe(rs),
                'mac probe': mac_probe(rs)}
    finally:
        rs.cleanup()


def copy_step(case):
    """root.sh's copy step on its own, with the built files in the upload folder."""
    rs = roottv.FakeRootSh()
    try:
        assert rs.root_sh('check').code == 0   # builds them
        for n in ('Probe.dll', 'Probe.runtimeconfig.json'):
            assert rs.tv('push', os.path.join(rs.work, 'probe', n), n).code == 0
        dll, config = (roottv.sha256(rs.work_file('probe/' + n)) for n in ('Probe.dll', 'Probe.runtimeconfig.json'))
        if case == 'empty sums':
            dll = config = ''
        elif case == 'short sums':
            dll, config = dll[:63], config[:63]
        elif case == 'upper case sums':
            dll, config = dll.upper(), config.upper()
        elif case == 'link in the upload folder':
            assert rs.tv('exec', '--command', 'mv {0}/Probe.dll {0}/real.dll && ln -s {0}/real.dll {0}/Probe.dll'
                         .format(UPLOADS)).code == 0
        r = rs.tv('exec', '--command', 'dll=%s config=%s\n%s' % (dll, config, probe_copy(rs)))
        return {'result': r, 'state': state_files(rs), 'tv probe': tv_probe(rs)}
    finally:
        rs.cleanup()


def link_in_root_folder():
    """Applied; then Probe.dll in the root folder is a link to a file with the very same content."""
    rs = roottv.FakeRootSh()
    try:
        assert rs.root_sh('apply').code == 0
        assert rs.tv('exec', '--command', 'cp {0}/Probe.dll /opt/same.dll && rm {0}/Probe.dll && '
                     'ln -s /opt/same.dll {0}/Probe.dll'.format(STATE)).code == 0
        rs.require_probe()
        return {'home.sh status': rs.run('home.sh', 'status'), 'runs': rs.probe_runs()}
    finally:
        rs.cleanup()


PLANTED = ('changed later', 'swapped upload')
COPY_STEP = ('empty sums', 'short sums', 'upper case sums', 'link in the upload folder')


REBUILD = ('QT_COMMIT', 'FP_COMMIT', 'TV_MODEL', 'TV_FIRMWARE', 'runtime-check.patch', 'DOTNET_VERSION', 'Probe.cs',
           'Probe.csproj', 'Probe.dll on the Mac', 'runtimeconfig on the Mac', 'nothing')
RUNS = {}


def setUpModule():
    roottv.require_tools()
    for value in BAD_TV_BUILD:
        RUNS['TV_BUILD %r' % value] = roottv.background(bad_tv_build, value)
    RUNS['other build'] = roottv.background(other_build)
    for name, text in list(GARBLED.items()) + list(GOOD.items()):
        RUNS['target_version ' + name] = roottv.background(target_version, text)
    for what in REBUILD:
        RUNS['rebuild ' + what] = roottv.background(rebuild, what)
    RUNS['build fails'] = roottv.background(build_fails)
    RUNS['modes'] = roottv.background(apply_modes)
    for how in ('upload', 'after check'):
        for name in ('Probe.dll', 'Probe.runtimeconfig.json'):
            RUNS['swapped %s %s' % (how, name)] = roottv.background(swapped, how, name)
    for name in ('Probe.dll', 'Probe.runtimeconfig.json'):
        RUNS['changed later ' + name] = roottv.background(changed_later, name)
    for fn in (originals_changed_probe, no_checksum_sent, no_sha256sum, no_sha256sum_restore, old_install_restore,
               sha256sum_in_bin, link_in_root_folder, id_full_path):
        RUNS[fn.__name__] = roottv.background(fn)
    for case in ROOT_FOLDER:
        for when in ('before apply', 'after apply'):
            RUNS['root folder %s, %s' % (case, when)] = roottv.background(root_folder, case, when)
    for case in PLANTED:
        RUNS['planted ' + case] = roottv.background(planted, case)
    for case in COPY_STEP:
        RUNS['copy step ' + case] = roottv.background(copy_step, case)


def tearDownModule():
    concurrent.futures.wait(list(RUNS.values()))
    left = roottv.leftovers()
    if left:
        raise AssertionError('roottv-* folders left behind: %s' % left)


def run(name):
    return RUNS[name].result()


class Checks(unittest.TestCase):
    def assertOk(self, result, what):
        self.assertEqual(result.code, 0, '%s:\n%s' % (what, result.output))

    def assertRefused(self, r, what, reached=()):
        """Exit not 0, nothing written, the TV as it was, and no call to the TV but `reached`."""
        self.assertNotEqual(r['result'].code, 0, '%s:\n%s' % (what, r['result'].output))
        self.assertEqual(r['writes'], [], what)
        self.assertFalse(r['changed'], what)
        self.assertEqual(r['tv calls'], list(reached), what)
        if not reached:
            self.assertEqual(r['reached the TV'], [], what)

    def assertSame(self, now, then, what=''):
        for part in LASTING:
            self.assertEqual(now[part], then[part], '%s %s' % (what, part))


class TvBuild(Checks):
    def test_tv_build_must_be_eight_digits_before_anything_reaches_the_tv(self):
        for value in BAD_TV_BUILD:
            r = run('TV_BUILD %r' % value)
            for action, result in r.items():
                with self.subTest(value=value, action=action):
                    self.assertRefused(result, action)
                    self.assertIn('TV_BUILD', result['result'].err)
                    self.assertIn('eight digits', result['result'].err)

    def test_the_build_the_tv_reports_must_match_exactly(self):
        for name in GARBLED:
            r = run('target_version ' + name)
            for action, result in r.items():
                with self.subTest(name, action=action):
                    self.assertRefused(result, action, BEFORE_BUILD.get(action, [TARGET]))
                    self.assertIn('/proc/target_version', result['result'].err)

    def test_a_build_as_tested_passes(self):
        for name in GOOD:
            r = run('target_version ' + name)
            with self.subTest(name):
                self.assertOk(r['check']['result'], 'check')
                self.assertIn('Firmware build %s, as in root.local.env.' % BUILD, r['check']['result'].out)
                self.assertOk(r['apply']['result'], 'apply')

    def test_another_build_stops_apply_and_restore(self):
        r = run('other build')
        self.assertOk(r['first apply'], 'apply on the tested build')
        for action in ('apply', 'restore', 'restore --build 20260302', 'check'):
            with self.subTest(action):
                self.assertRefused(r[action], action, BEFORE_BUILD.get(action, [TARGET]))
                self.assertIn('no longer on build %s' % BUILD, r[action]['result'].err)
                self.assertIn('reports %s' % OTHER, r[action]['result'].err)
        self.assertIn('restore --build', r['restore']['result'].err)   # the way to undo, named

    def test_apply_has_no_override(self):
        r = run('other build')['apply --build ' + OTHER]
        self.assertRefused(r, 'apply --build')
        self.assertIn('apply', r['result'].err)

    def test_a_malformed_override_reaches_nothing(self):
        r = run('other build')
        for action in ('restore --build 2026030', 'restore --build', 'restore --build %s extra' % OTHER,
                       'restore --other ' + OTHER):
            with self.subTest(action):
                self.assertRefused(r[action], action)

    def test_restore_on_another_build_with_the_build_the_tv_reports(self):
        r = run('other build')
        result = r['restore --build ' + OTHER]
        self.assertOk(result, 'restore --build')
        self.assertIn('%s, not %s' % (OTHER, BUILD), result.err)
        self.assertIn("Done: the TV's own values are back.", result.out)
        for snapshot in (r['restored'], r['initial']):
            snapshot['files'].pop('/proc/target_version')   # the firmware update, not ours
        self.assertSame(r['restored'], r['initial'])


class BuiltFiles(Checks):
    def test_an_earlier_install_is_built_once_then_reused(self):
        r = run('rebuild nothing')
        self.assertOk(r['first check'], 'first check')
        self.assertEqual([c[0] for c in r['first builds']], ['qt-build', 'mac-dotnet'])
        self.assertNotEqual(r['probe 1'][0], 'fake Probe\n')   # built, not the file from before
        self.assertOk(r['second check'], 'second check')
        self.assertEqual(r['second builds'], [])
        self.assertEqual(r['apply builds'], [])
        self.assertEqual(r['apply again builds'], [])

    def test_a_change_in_what_they_are_built_from_builds_them_again(self):
        for what in REBUILD[:-1]:
            r = run('rebuild ' + what)
            with self.subTest(what):
                self.assertOk(r['apply'], 'apply')
                self.assertEqual([c[0] for c in r['apply builds']], ['qt-build', 'mac-dotnet'])
                self.assertEqual(r['apply again builds'], [])
                self.assertOk(r['apply again'], 'apply again')
                self.assertEqual(r['tv probe'], r['probe 2'])   # the TV runs what was built
                self.assertEqual(r['payload'], 'fake payload\n')
                if what.endswith('on the Mac'):
                    self.assertEqual(r['probe 2'], r['probe 1'])   # built again from the same sources
                    self.assertIn('changed since it was built', r['apply'].err)

    def test_the_profile_follows_the_model_and_firmware(self):
        for what, key, value in (('TV_MODEL', 'model', 'TQ65LS03BGUXXC'),
                                 ('TV_FIRMWARE', 'firmware', 'T-PTMDEUC-1800.0, BT - S')):
            with self.subTest(what):
                self.assertEqual(json.loads(run('rebuild ' + what)['profile']).get(key), value)

    def test_probe_sources_reach_the_tv(self):
        r = run('rebuild Probe.cs')
        self.assertNotEqual(r['probe 2'][0], r['probe 1'][0])
        self.assertEqual(r['tv probe'][0], r['probe 2'][0])

    def test_a_failed_build_stops_before_the_tv_and_runs_again(self):
        r = run('build fails')
        self.assertRefused(r, 'apply with a failing build')
        self.assertEqual(r['probe after'], (None, None))   # nothing half-built left to push
        self.assertOk(r['apply again'], 'apply again')
        self.assertEqual([c[0] for c in r['builds again']], ['qt-build', 'mac-dotnet'])
        self.assertEqual(r['tv probe'], r['mac probe'])


class ProbeOnTheTV(Checks):
    def test_probe_is_copied_private_and_checked_before_every_run(self):
        r = run('modes')
        self.assertEqual(r['before'], [0o757, 0o757])
        self.assertOk(r['apply'], 'apply')
        self.assertEqual(r['modes'], {'Probe.dll': 0o600, 'Probe.runtimeconfig.json': 0o600, 'original.txt': 0o600})
        self.assertEqual(r['folder mode'], 0o700)
        self.assertEqual(r['tv probe'], r['mac probe'])
        self.assertEqual(set(r['runs']), {roottv.sha256(r['mac probe'][0])})
        self.assertTrue(r['checked runs'])
        for n in r['checked runs']:
            self.assertGreaterEqual(n, 2)   # Probe.dll and its runtimeconfig, before each run
        self.assertEqual(r['uploads left'], [])
        self.assertEqual([n for n in r['state files'] if n.startswith('.') or n.endswith(('.new', '.tmp'))], [])

    def test_a_file_swapped_in_the_upload_folder_is_never_copied_or_run(self):
        for how in ('upload', 'after check'):
            for name in ('Probe.dll', 'Probe.runtimeconfig.json'):
                r = run('swapped %s %s' % (how, name))
                with self.subTest(how=how, name=name):
                    self.assertEqual(len(r['swapped']), 1)   # the swap happened
                    self.assertNotEqual(r['result'].code, 0, r['result'].output)
                    self.assertEqual(r['writes'], [])
                    self.assertFalse(r['changed'])
                    self.assertIn(name, r['result'].err)
                    self.assertIn('checksum', r['result'].err)
                    self.assertEqual(r['runs'], [])
                    for f in r['tv files'].values():
                        self.assertTrue(f is None or 'swapped' not in f[0], f)
                    self.assertEqual(r['uploads left'], [])
                    self.assertEqual([n for n in r['state files'] if n.startswith('.')], [])
                    exec_calls = [c for c in r['tv calls'] if c[0] == 'exec' and not c[1].startswith('snapshot.sh')]
                    self.assertEqual(exec_calls, [])   # stopped before originals.sh

    def test_a_probe_changed_later_never_runs(self):
        for name in ('Probe.dll', 'Probe.runtimeconfig.json'):
            r = run('changed later ' + name)
            with self.subTest(name):
                self.assertOk(r['apply'], 'apply')
                self.assertEqual(r['runs'], [])
                self.assertEqual([c for c in r['writes'] if c[0] == 'dotnet'], [])   # no set-home
                self.assertIn(name, r['status'].err)
                for key in ('home.sh status', 'home.sh apply', 'home.sh restore'):
                    self.assertIn("isn't the one root.sh built", r[key].err, key)
                self.assertNotEqual(r['home.sh apply'].code, 0)
                self.assertNotEqual(r['home.sh restore'].code, 0)
                # restore puts the built one back first, then undoes everything
                self.assertOk(r['restore'], 'restore')
                self.assertEqual(r['tv probe'], r['mac probe'])
                self.assertEqual(set(r['runs after restore']), {r['good']})
                self.assertSame(r['restored'], r['initial'])

    def test_originals_record_nothing_with_a_changed_probe(self):
        r = run('originals_changed_probe')
        self.assertNotEqual(r['result'].code, 0)
        self.assertIsNone(r['original'])
        self.assertEqual(r['runs'], [])

    def test_no_checksum_sent_no_run(self):
        r = run('no_checksum_sent')
        self.assertEqual(r['runs'], [])
        self.assertIn('No checksum', r['result'].err)

    def test_without_sha256sum_nothing_runs(self):
        r = run('no_sha256sum')
        apply = r['apply']
        self.assertNotEqual(apply['result'].code, 0, apply['result'].output)
        self.assertEqual(apply['writes'], [])
        self.assertFalse(apply['changed'])
        self.assertEqual([c for c in apply['tv calls'] if c[0] == 'exec' and not c[1].startswith('snapshot.sh')], [])
        self.assertIn('sha256sum', apply['result'].err)
        self.assertEqual(r['tv files'], {'Probe.dll': None, 'Probe.runtimeconfig.json': None})
        self.assertEqual(r['runs'], [])
        self.assertEqual(r['uploads left'], [])

    def test_without_sha256sum_restore_puts_back_all_but_home(self):
        r = run('no_sha256sum_restore')
        self.assertOk(r['apply'], 'apply')
        self.assertNotEqual(r['restore'].code, 0)
        self.assertIn('sha256sum', r['restore'].err)
        summary = r['restore'].output[r['restore'].output.index('== Summary'):]
        self.assertIn('Probe.dll on the TV: NOT OK', summary)
        self.assertIn('Home button: NOT OK', summary)
        self.assertIn('Apps, preferences and stop markers: OK', summary)
        self.assertIn('Step C: OK', summary)
        self.assertEqual(r['runs'], [])
        for part in ('registry', 'was', 'marker files'):
            self.assertEqual(r['restored'][part], r['initial'][part], part)
        self.assertEqual(r['restored']['home main'], FRAME_TV)   # Probe can't run: left, and NOT OK
        self.assertIn('sha256sum', r['home.sh status'].err)

    def test_an_earlier_install_can_still_undo(self):
        r = run('old_install_restore')
        self.assertOk(r['apply'], 'apply')
        self.assertOk(r['restore'], 'restore')
        self.assertEqual([c[0] for c in r['builds']], ['qt-build', 'mac-dotnet'])
        self.assertEqual(r['tv probe'], r['mac probe'])
        self.assertEqual(r['modes'], [0o600, 0o600])
        self.assertEqual(set(r['runs']), {roottv.sha256(r['mac probe'][0])})
        self.assertSame(r['restored'], r['initial'])


class RootFolderAndChecksumTool(Checks):
    def test_a_root_folder_not_only_roots_is_never_used(self):
        for case in ROOT_FOLDER:
            for when in ('before apply', 'after apply'):
                r = run('root folder %s, %s' % (case, when))
                with self.subTest(case, when=when):
                    self.assertNotEqual(r['result'].code, 0, r['result'].output)
                    self.assertIn('not a folder owned by root that only root can write to', r['result'].err)
                    self.assertEqual(r['writes'], [])
                    self.assertFalse(r['changed'])
                    self.assertEqual(r['runs'], [])   # Probe never ran, status included
                    self.assertEqual([c for c in r['tv calls']
                                      if c[0] == 'exec' and not c[1].startswith('snapshot.sh')], [])
                    if when == 'after apply':
                        for key in ('home.sh status', 'status'):
                            result = r[key] if key == 'home.sh status' else r[key]['result']
                            self.assertIn("isn't a folder owned by root that only root can write to", result.err)
                        self.assertEqual(r['status']['writes'], [])
                    if case.startswith('no ls'):
                        self.assertIn('no ls in /bin or /usr/bin', r['result'].err)
                    if case == 'link' and when == 'before apply':
                        self.assertEqual(r['state files'], [])   # nothing copied through the link

    def test_id_comes_from_usr_bin_or_bin(self):
        r = run('id_full_path')
        self.assertOk(r['lying id on PATH'], 'lying id on PATH')
        self.assertOk(r['id in /bin'], 'id in /bin')
        self.assertNotEqual(r['no id'].code, 0)
        self.assertIn('Needs root.', r['no id'].err)

    def test_a_sha256sum_on_path_is_never_used(self):
        for case in PLANTED:
            r = run('planted ' + case)
            with self.subTest(case):
                self.assertOk(r['first apply'], 'first apply')
                self.assertEqual(r['runs'], [])
                self.assertNotIn('swapped', r['tv probe'][0])
                self.assertTrue(r['planted calls'])   # the TV's own one did the checking
                if case == 'changed later':
                    self.assertIn("isn't the one root.sh built", r['home.sh status'].err)
                else:
                    self.assertNotEqual(r['apply'].code, 0)
                    self.assertIn('does not match the checksum', r['apply'].err)

    def test_sha256sum_in_bin_is_used(self):
        r = run('sha256sum_in_bin')
        self.assertOk(r['apply'], 'apply')
        self.assertEqual(r['tv probe'], r['mac probe'])
        self.assertEqual(set(r['runs']), {roottv.sha256(r['mac probe'][0])})

    def test_the_copy_step_checks_its_sums_and_links(self):
        for case in COPY_STEP:
            r = run('copy step ' + case)
            with self.subTest(case):
                self.assertNotEqual(r['result'].code, 0, r['result'].output)
                self.assertNotIn('checked', r['result'].out)
                self.assertIsNone(r['tv probe'])
                self.assertEqual([n for n in r['state'] if n.startswith('.')], [])
                self.assertIn('is a symlink' if case.startswith('link') else 'No valid checksum', r['result'].err)

    def test_a_link_in_the_root_folder_is_reported_as_one(self):
        r = run('link_in_root_folder')
        self.assertIn('Probe.dll is a symlink', r['home.sh status'].err)
        self.assertEqual(r['runs'], [])


if __name__ == '__main__':
    unittest.main()
