"""Undo finishes and puts the right values back (tools/root/, on the fake TV of roottv.py).

1. root.sh apply and restore run every step whatever one of them says, and end with a summary of each step and a
   total; restore follows what was recorded, so a unit the TV lacks or a Home key without a value doesn't stop it.
2. Every write is checked, by its result and by reading it back: a failed or lost write is NOT OK, never OK.
3. The original values are recorded only when every one was read and looks like the TV's own, and the copy on the
   Mac is never overwritten; a record from the earlier originals.sh still works.

The runs start side by side when the module loads, as in test_root_harness.py.
"""
import concurrent.futures
import os
import re
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import roottv  # noqa: E402

L = roottv.frame_lists()
APPS, PREFS, STOPS, MASKS, HOME_KEYS = L['apps'], L['prefs'], L['stops'], L['masks'], L['home_keys']
FRAME_TV = L['frame_tv']
OFF = 'true false false'
SHELLS = ['/bin/sh', roottv.DASH or 'dash']
SCRIPTS = ('privacy.sh', 'home.sh', 'masks.sh')
TITLES = {'privacy.sh': 'Apps, preferences and stop markers', 'home.sh': 'Home button', 'masks.sh': 'Step C'}
# What the TV keeps over a restart; snapshot()'s views by list ('apps', 'prefs'...) follow frame.sh as it is now.
LASTING = ('registry', 'was', 'vconf', 'marker files', 'home main', 'files')


def unit_file(marker):
    return ('[Unit]\nDescription=x\nConditionPathExists=!%s/%s\n\n[Service]\nExecStart=/usr/bin/x\n'
            % (L['markers'], marker))


def recorded(shell='/bin/sh', prepare=None):
    """A fake TV with Probe.dll and its original values recorded."""
    tv = roottv.FakeTV(shell)
    try:
        tv.put_probe()
        if prepare:
            prepare(tv)
        r = tv.run('originals.sh')
        assert r.code == 0, r.output
        return tv
    except BaseException:
        tv.cleanup()
        raise


def run_all(tv, action, scripts=SCRIPTS):
    return {s: tv.run(s, action) for s in scripts}


def old_record(tv):
    """original.txt as the earlier originals.sh writes it for this fake TV's values as they are now."""
    lines = ['app %s %s' % (a, tv.app(a) or 'missing') for a in APPS]
    words = {'1': 'True', '0': 'False'}   # bools as vconftool shows them on the tested Frame
    lines += ['pref %s %s' % (k, tv.pref(k) if tv.plain_vconf or t != 'bool' else words[tv.pref(k)])
              for k, t, _ in PREFS]
    lines.append('preload - %s' % tv.preload())
    lines += ['stop %s %s %s %s' % (u, m, 'present' if tv.marker(m) else 'absent', tv.unit(u)[0]) for u, m in STOPS]
    lines.append('home main %s' % tv.home())
    lines += ['home %s %s' % (k, tv.pref(k)) for k in HOME_KEYS]
    return '\n'.join(lines) + '\n'


# 1. root.sh: every step, a summary and a total

def root_sh(before_apply=None, before_restore=None, apply_fault=None, restore_fault=None, restore=True,
            restore_again=False):
    tv = roottv.FakeRootSh()
    try:
        if before_apply:
            before_apply(tv)
        out = {'initial': tv.snapshot()}
        if apply_fault:
            tv.fault(*apply_fault)
        out['apply'] = tv.root_sh('apply')
        out['apply calls'] = tv.tv_calls()
        out['applied'] = tv.snapshot()
        out['original'] = tv.original()
        out['mac copy'] = tv.work_file('original.txt')
        out['mac files'] = sorted(n for n in os.listdir(tv.work) if n.startswith('original'))
        out['mac extra'] = [tv.work_file(n) for n in out['mac files'] if n != 'original.txt']
        tv.clear_faults()
        if not restore:
            out['apply again'] = tv.root_sh('apply')
            out['mac files again'] = sorted(n for n in os.listdir(tv.work) if n.startswith('original'))
            out['mac copy again'] = tv.work_file('original.txt')
            return out
        if before_restore:
            before_restore(tv)
        tv.clear_calls()
        if restore_fault:
            tv.fault(*restore_fault)
        out['restore'] = tv.root_sh('restore')
        out['restore calls'] = tv.tv_calls()
        if restore_again:
            tv.clear_faults()
            out['restore again'] = tv.root_sh('restore')
        out['restored'] = tv.snapshot()
        out['work files'] = sorted(os.listdir(tv.work))
        out['original after'] = tv.original()
        return out
    finally:
        tv.cleanup()


def empty_startup_key(tv):
    """The record as on a firmware where startup_appid had no value."""
    tv.write_original(re.sub(r'(?m)^home db/appfw/startup_appid .*$', 'home db/appfw/startup_appid ', tv.original()))


def home_on_frame_tv_record(tv):
    """The record as the earlier originals.sh made it on a TV whose Home already opened Frame TV."""
    text = re.sub(r'(?m)^home main .*$', 'home main ' + FRAME_TV, tv.original())
    tv.write_original(re.sub(r'(?m)^(home db/appfw/\S+) .*$', r'\1 ' + FRAME_TV, text))


def only_app_lines(tv):
    tv.write_original(''.join(l + '\n' for l in tv.original().split('\n') if l.startswith('app ')))


def empty_pref_record(tv):
    tv.write_original(re.sub(r'(?m)^pref %s .*$' % re.escape(PREFS[0][0]), 'pref %s ' % PREFS[0][0], tv.original()))


def preload_json(literal):
    def prepare(tv):
        with tv.db('was') as c:
            c.execute("UPDATE WASConfigTable SET value=json_set(value, '$.rsp.preloadByCountry', json(?)) "
                      "WHERE name='RESERVED_18'", (literal,))
        c.close()
    return prepare


ROOT_SH = {
    'normal': {},
    'restore, a record with Home on Frame TV': {'before_restore': home_on_frame_tv_record},
    'restore, a record with only its app lines': {'before_restore': only_app_lines},
    'restore, a junk record': {'before_restore': lambda tv: tv.write_original('junk\n')},
    'restore, a record with blank lines': {'before_restore': lambda tv: tv.write_original(
        tv.original().replace('\npref ', '\n  \npref ', 1) + '\n\t\n')},
    'restore, a preference recorded without a value': {'before_restore': empty_pref_record},
    'a firmware with an empty startup key': {'before_apply': lambda tv: tv.set_pref('db/appfw/startup_appid', '')},
    'a TV without one preference key': {'before_apply': lambda tv: tv.remove_pref(PREFS[1][0])},
    'preloadByCountry as a JSON boolean': {'before_apply': preload_json('true')},
    'preloadByCountry as a JSON number': {'before_apply': preload_json('1')},
    'a step C unit off before apply': {'before_apply': lambda tv: tv.set_unit(MASKS[2], 'inactive', 'disabled')},
    'step C list shorter at restore': {'before_restore': lambda tv: tv.set_list('MASKS', MASKS[1:])},
    'restore killed, then again': {'restore_fault': ('tv', 'kill', '*privacy.sh*restore*'), 'restore_again': True},
    'restore, home.sh fails': {'restore_fault': ('tv', 'fail', '*home.sh*restore*')},
    'restore, privacy.sh fails': {'restore_fault': ('tv', 'fail', '*privacy.sh*restore*')},
    'restore, masks.sh fails': {'restore_fault': ('tv', 'fail', '*masks.sh*restore*')},
    'restore, a unit the TV lacks': {'before_restore': lambda tv: tv.remove_unit(MASKS[0])},
    'restore, a Home key without a value': {'before_restore': empty_startup_key},
    'apply, an app the TV lacks': {'before_apply': lambda tv: tv.remove_app(APPS[0])},
    'apply, privacy.sh fails': {'apply_fault': ('tv', 'fail', '*privacy.sh*apply*'), 'restore': False},
    'apply, home.sh fails': {'apply_fault': ('tv', 'fail', '*home.sh*apply*'), 'restore': False},
    'apply, the Mac has another copy': {'before_apply': lambda tv: tv.put_work('original.txt', 'an older copy\n'),
                                        'restore': False},
    'apply, the copy to the Mac fails': {'apply_fault': ('tv', 'fail', 'pull *'), 'restore': False},
}


# 2. Each write, and each step of the TV scripts, failing

def tv_fault(script, action, fault, applied=False):
    tv = recorded()
    try:
        out = {'initial': tv.snapshot()}
        if applied:
            for s, r in run_all(tv, 'apply').items():
                assert r.code == 0, r.output
        tv.clear_calls()
        tv.fault(*fault)
        out['result'] = tv.run(script, action)
        out['after'] = tv.snapshot()
        out['writes'] = tv.writes()
        return out
    finally:
        tv.cleanup()


VOICE, PRELAUNCH, TV_PLUS = PREFS[0][0], PREFS[1][0], PREFS[2][0]
STOP_UNIT = STOPS[0][0]
# name: (script, action, applied first, fault)
WRITES = {
    'registry write fails': ('privacy.sh', 'apply', False, ('sqlite3', 'fail', '*BEGIN IMMEDIATE*package_app_info*')),
    'registry write fails after writing': ('privacy.sh', 'apply', False,
                                           ('sqlite3', 'fail-after', '*BEGIN IMMEDIATE*package_app_info*')),
    'registry write does nothing': ('privacy.sh', 'apply', False,
                                    ('sqlite3', 'empty', '*BEGIN IMMEDIATE*package_app_info*')),
    'registry check fails before writing': ('privacy.sh', 'apply', False,
                                            ('sqlite3', 'garbage', '*pkgmgr_parser.db PRAGMA quick_check*', '1')),
    'registry write fails in restore': ('privacy.sh', 'restore', True,
                                        ('sqlite3', 'fail', '*BEGIN IMMEDIATE*package_app_info*')),
    'preference write fails': ('privacy.sh', 'apply', False, ('vconftool', 'fail', 'set * %s *' % VOICE)),
    'preference write does nothing': ('privacy.sh', 'apply', False, ('vconftool', 'empty', 'set * %s *' % VOICE)),
    'preference write fails in restore': ('privacy.sh', 'restore', True, ('vconftool', 'fail', 'set * %s *' % TV_PLUS)),
    'preload write fails': ('privacy.sh', 'apply', False, ('sqlite3', 'fail', '*webappservice.db*BEGIN IMMEDIATE*')),
    'preload write does nothing': ('privacy.sh', 'apply', False,
                                   ('sqlite3', 'empty', '*webappservice.db*BEGIN IMMEDIATE*')),
    'preload check fails before writing': ('privacy.sh', 'apply', False,
                                           ('sqlite3', 'garbage', '*webappservice.db PRAGMA quick_check*', '1')),
    'stop fails': ('privacy.sh', 'apply', False, ('systemctl', 'fail', 'stop * %s' % STOP_UNIT)),
    'start fails in restore': ('privacy.sh', 'restore', True, ('systemctl', 'fail', 'start * %s' % STOP_UNIT)),
    'set-home does nothing': ('home.sh', 'apply', False, ('dotnet', 'empty', '*set-home*')),
    'set-home does nothing in restore': ('home.sh', 'restore', True, ('dotnet', 'empty', '*set-home*')),
    'Home key write does nothing in restore': ('home.sh', 'restore', True,
                                               ('vconftool', 'empty', 'set * db/appfw/startup_appid *')),
    'Home key write fails in restore': ('home.sh', 'restore', True,
                                        ('vconftool', 'fail', 'set * db/appfw/booting_appid_backup *')),
    'mask fails': ('masks.sh', 'apply', False, ('systemctl', 'fail', 'mask *', '2')),
    'unmask fails in restore': ('masks.sh', 'restore', True, ('systemctl', 'fail', 'unmask *', '2')),
}


# 3. Recording the original values

def originals(prepare=None, fault=None):
    tv = roottv.FakeTV()
    try:
        tv.put_probe()
        if prepare:
            prepare(tv)
        if fault:
            tv.fault(*fault)
        out = {'result': tv.run('originals.sh'), 'original': tv.original()}
        tv.clear_faults()
        out['again'] = tv.run('originals.sh')
        out['original again'] = tv.original()
        out['old record'] = old_record(tv)
        return out
    finally:
        tv.cleanup()


def home_on_frame_tv(tv):
    tv.sh('"$FAKE_ROOT/usr/bin/dotnet" "$FAKE_ROOT%s/Probe.dll" set-home %s' % (L['state'], FRAME_TV))
    tv.set_pref('db/appfw/home_appid', FRAME_TV)


def every_app_off(tv):
    for app in APPS:
        tv.set_app(app, OFF)


# name: (prepare, fault); each of these must record nothing
NOT_RECORDED = {
    'an app read error': (None, ('sqlite3', 'fail', "*app_id='%s'*" % APPS[1])),
    'an app row that reads as junk': (None, ('sqlite3', 'garbage', "*app_id='%s'*" % APPS[1])),
    'a preference read error': (None, ('vconftool', 'fail', 'get %s' % TV_PLUS)),
    'a preload read error': (None, ('sqlite3', 'fail', '*WASConfigTable*')),
    'a unit state that reads as junk': (None, ('systemctl', 'garbage', 'is-active %s' % STOP_UNIT)),
    'a Home key read error': (None, ('vconftool', 'fail', 'get db/appfw/startup_appid')),
    'Home already on Frame TV': (home_on_frame_tv, None),
    'every app already off': (every_app_off, None),
    'killed halfway': (None, ('vconftool', 'kill', 'get %s' % TV_PLUS)),
}


# 4. Undo follows the record, not today's lists

def lists_changed(shell):
    """Applied, then frame.sh loses the first app, preference, stop and the last two Home keys before restore."""
    tv = recorded(shell)
    try:
        out = {'initial': tv.snapshot(), 'apply': run_all(tv, 'apply', ('privacy.sh', 'home.sh'))}
        tv.set_list('APPS', APPS[1:])
        tv.set_list('PREFS', PREFS[1:])
        tv.set_list('STOPS', STOPS[1:])
        tv.set_list('HOME_KEYS', HOME_KEYS[:1])
        out['restore'] = run_all(tv, 'restore', ('privacy.sh', 'home.sh'))
        out['restored'] = tv.snapshot()
        return out
    finally:
        tv.cleanup()


RETIRED = ('slive-provider-daemon.service', 'slive-provider-daemon')


def retired_stop(shell):
    """A stop that the first version applied and today's list no longer has."""
    tv = roottv.FakeTV(shell)
    try:
        tv.put_probe()
        tv.set_unit(RETIRED[0], 'active', 'enabled', unit_file(RETIRED[1]))
        out = {'initial': tv.snapshot()}
        tv.set_list('STOPS', STOPS + [RETIRED])   # the first version's list
        assert tv.run('originals.sh').code == 0
        out['apply'] = tv.run('privacy.sh', 'apply')
        out['applied'] = tv.snapshot()
        tv.set_list('STOPS', STOPS)   # today's
        out['status'] = tv.run('privacy.sh', 'status')
        out['restore'] = tv.run('privacy.sh', 'restore')
        out['restored'] = tv.snapshot()
        return out
    finally:
        tv.cleanup()


ADDED = ('sample-added.service', 'sample-added')


def unusable_records(shell):
    """A preference recorded empty, preloadByCountry recorded as a JSON boolean, and a stop on the list that was never
    recorded: apply leaves all three alone, and restore still runs through."""
    tv = recorded(shell)
    try:
        tv.set_unit(ADDED[0], 'active', 'enabled', unit_file(ADDED[1]))
        out = {'initial': tv.snapshot()}
        text = re.sub(r'(?m)^pref %s .*$' % re.escape(VOICE), 'pref %s ' % VOICE, tv.original())
        tv.write_original(text.replace('preload - true', 'preload - 1'))
        tv.set_list('STOPS', [ADDED] + STOPS)
        out['apply'] = tv.run('privacy.sh', 'apply')
        out['applied'] = tv.snapshot()
        out['restore'] = tv.run('privacy.sh', 'restore')
        out['restored'] = tv.snapshot()
        return out
    finally:
        tv.cleanup()


def missing_mask_unit(shell):
    tv = recorded(shell)
    try:
        tv.remove_unit(MASKS[0])
        out = {'initial': tv.snapshot(), 'apply': tv.run('masks.sh', 'apply'), 'applied': tv.snapshot(),
               'restore': tv.run('masks.sh', 'restore'), 'restored': tv.snapshot()}
        return out
    finally:
        tv.cleanup()


def app_changed_before_apply(shell):
    """One app gone from the TV since the record, one changed by Samsung: apply leaves both and says so."""
    tv = recorded(shell)
    try:
        tv.remove_app(APPS[0])
        tv.set_app(APPS[1], 'false false true')
        out = {'initial': tv.snapshot(), 'apply': tv.run('privacy.sh', 'apply'), 'applied': tv.snapshot(),
               'status': tv.run('privacy.sh', 'status'), 'restore': tv.run('privacy.sh', 'restore'),
               'restored': tv.snapshot()}
        return out
    finally:
        tv.cleanup()


def upgrade(shell):
    """original.txt as the earlier originals.sh wrote it, with an app recorded 'missing' after a read error, then
    apply and restore with today's scripts."""
    tv = roottv.FakeTV(shell)
    try:
        tv.put_probe()
        out = {'initial': tv.snapshot()}
        text = old_record(tv)
        text = re.sub(r'(?m)^app %s .*$' % re.escape(APPS[2]), 'app %s missing' % APPS[2], text)
        tv.write_original(text)
        out['originals'] = tv.run('originals.sh')
        out['original'] = tv.original()
        out['record'] = text
        out['apply'] = run_all(tv, 'apply')
        out['applied'] = tv.snapshot()
        out['restore'] = run_all(tv, 'restore')
        out['restored'] = tv.snapshot()
        return out
    finally:
        tv.cleanup()


def vconf_formats(plain, fault=None):
    """Record, apply and restore preferences with vconftool printing as the tested Frame does ('value = False
    (Boolean)'), or in the lower-case form; fault: one for restore."""
    tv = roottv.FakeTV(plain_vconf=plain)
    try:
        tv.put_probe()
        out = {'initial': tv.snapshot(), 'shown': tv.sh('vconftool get %s' % VOICE).out}
        assert tv.run('originals.sh').code == 0
        out['original'] = tv.original()
        out['apply'] = tv.run('privacy.sh', 'apply')
        out['applied'] = tv.snapshot()
        if fault:
            tv.fault(*fault)
        out['restore'] = tv.run('privacy.sh', 'restore')
        out['restored'] = tv.snapshot()
        return out
    finally:
        tv.cleanup()


RUNS = {}


def setUpModule():
    roottv.require_tools()
    for name, kwargs in ROOT_SH.items():
        RUNS['root.sh ' + name] = roottv.background(root_sh, **kwargs)
    for name, (script, action, applied, fault) in WRITES.items():
        RUNS[name] = roottv.background(tv_fault, script, action, fault, applied)
    RUNS['record'] = roottv.background(originals)
    RUNS['vconf tv format'] = roottv.background(vconf_formats, False)
    RUNS['vconf tv format, write fails'] = roottv.background(vconf_formats, False,
                                                             ('vconftool', 'fail', 'set * %s *' % VOICE))
    RUNS['vconf plain format'] = roottv.background(vconf_formats, True)
    for name, (prepare, fault) in NOT_RECORDED.items():
        RUNS['record, ' + name] = roottv.background(originals, prepare, fault)
    for shell in SHELLS:
        for fn in (lists_changed, retired_stop, unusable_records, missing_mask_unit, app_changed_before_apply,
                   upgrade):
            RUNS['%s %s' % (fn.__name__, shell)] = roottv.background(fn, shell)


def tearDownModule():
    concurrent.futures.wait(list(RUNS.values()))
    left = roottv.leftovers()
    if left:
        raise AssertionError('roottv-* folders left behind: %s' % left)


def run(name):
    return RUNS[name].result()


class Checks(unittest.TestCase):
    def assertCode(self, result, code, what):
        if code == 0:
            self.assertEqual(result.code, 0, '%s:\n%s' % (what, result.output))
        else:
            self.assertNotEqual(result.code, 0, '%s:\n%s' % (what, result.output))

    def assertSame(self, now, then, parts=LASTING, what=''):
        for part in parts:
            self.assertEqual(now[part], then[part], '%s %s' % (what, part))

    def summary(self, result):
        """The lines after '== Summary'."""
        out = result.output
        self.assertIn('== Summary', out)
        return out[out.index('== Summary'):]


class RestoreRunsEveryStep(Checks):
    def test_restore_runs_every_step_and_reports_each(self):
        for script in SCRIPTS:
            with self.subTest(script):
                r = run('root.sh restore, %s fails' % script)
                self.assertCode(r['restore'], 1, 'restore')
                self.assertCountEqual([c[1] for c in r['restore calls'] if c[0] == 'exec'],
                                      ['%s restore' % s for s in SCRIPTS])
                summary = self.summary(r['restore'])
                for s in SCRIPTS:
                    self.assertIn('%s: %s' % (TITLES[s], 'NOT OK' if s == script else 'OK'), summary)
                self.assertIn('NOT OK', r['restore'].err)
                self.assertNotIn("the TV's own values are back", r['restore'].output)
                restored, initial = r['restored'], r['initial']
                if script != 'privacy.sh':
                    for part in ('registry', 'was', 'marker files'):
                        self.assertEqual(restored[part], initial[part], part)
                if script != 'home.sh':
                    self.assertEqual(restored['home main'], initial['home main'])
                    self.assertEqual(restored['home keys'], initial['home keys'])
                if script != 'masks.sh':
                    for unit in MASKS:
                        self.assertEqual(restored['units'][unit], initial['units'][unit], unit)

    def test_restore_in_order_of_importance(self):
        r = run('root.sh normal')
        self.assertCode(r['restore'], 0, 'restore')
        self.assertEqual([c[1] for c in r['restore calls'] if c[0] == 'exec'],
                         ['home.sh restore', 'privacy.sh restore', 'masks.sh restore'])
        summary = self.summary(r['restore'])
        for s in SCRIPTS:
            self.assertIn('%s: OK\n' % TITLES[s], summary)
        self.assertIn("Done: the TV's own values are back.", summary)
        self.assertEqual(r['restored'], r['initial'])

    def test_a_unit_the_tv_lacks_does_not_stop_restore(self):
        r = run('root.sh restore, a unit the TV lacks')
        self.assertCode(r['restore'], 0, 'restore')
        self.assertIn('%s: not on this TV' % MASKS[0], r['restore'].output)
        self.assertSame(r['restored'], r['initial'])
        self.assertEqual(r['restored']['home keys'], r['initial']['home keys'])

    def test_a_home_key_recorded_empty_is_put_back_empty(self):
        r = run('root.sh restore, a Home key without a value')
        self.assertCode(r['restore'], 0, 'restore')
        self.assertIn('Home button: OK\n', self.summary(r['restore']))
        for part in ('registry', 'was', 'marker files', 'home main'):
            self.assertEqual(r['restored'][part], r['initial'][part], part)
        keys = dict(r['restored']['home keys'])
        self.assertEqual(keys.pop('db/appfw/startup_appid'), '')   # what the record says
        self.assertEqual(keys, {k: v for k, v in r['initial']['home keys'].items() if k != 'db/appfw/startup_appid'})


class OurValueStays(Checks):
    """Restore that can't put a value back while ours is still there is NOT OK; it still does all else it can."""

    def test_a_record_with_home_on_frame_tv_is_not_ok(self):
        r = run('root.sh restore, a record with Home on Frame TV')
        self.assertCode(r['restore'], 1, 'restore')
        summary = self.summary(r['restore'])
        self.assertIn('Home button: NOT OK', summary)
        self.assertIn('Apps, preferences and stop markers: OK', summary)
        self.assertNotIn('Done', summary)
        self.assertIn('docs/root.md', r['restore'].output)
        self.assertEqual(r['restored']['home main'], FRAME_TV)
        for part in ('registry', 'was', 'marker files'):
            self.assertEqual(r['restored'][part], r['initial'][part], part)

    def test_an_incomplete_record_is_not_ok_and_the_rest_is_put_back(self):
        r = run('root.sh restore, a record with only its app lines')
        self.assertCode(r['restore'], 1, 'restore')
        summary = self.summary(r['restore'])
        self.assertIn('Home button: NOT OK', summary)
        self.assertIn('Apps, preferences and stop markers: NOT OK', summary)
        self.assertIn('incomplete', r['restore'].output)
        self.assertEqual(r['restored']['registry'], r['initial']['registry'])   # what it has, it put back
        for unit in MASKS:
            self.assertEqual(r['restored']['units'][unit], r['initial']['units'][unit], unit)

    def test_a_junk_record_is_not_ok(self):
        r = run('root.sh restore, a junk record')
        self.assertCode(r['restore'], 1, 'restore')
        self.assertIn('damaged', r['restore'].output)
        for unit in MASKS:
            self.assertEqual(r['restored']['units'][unit], r['initial']['units'][unit], unit)

    def test_blank_lines_in_the_record_are_not_damage(self):
        r = run('root.sh restore, a record with blank lines')
        self.assertCode(r['restore'], 0, 'restore')
        self.assertNotIn('damaged', r['restore'].output)
        self.assertEqual(r['restored'], r['initial'])

    def test_a_preference_still_at_our_value_is_not_ok(self):
        r = run('root.sh restore, a preference recorded without a value')
        self.assertCode(r['restore'], 1, 'restore')
        self.assertIn('Apps, preferences and stop markers: NOT OK', self.summary(r['restore']))
        self.assertEqual(r['restored']['prefs'][VOICE], '0')
        for key, _, _ in PREFS[1:]:
            self.assertEqual(r['restored']['prefs'][key], r['initial']['prefs'][key], key)
        self.assertEqual(r['restored']['registry'], r['initial']['registry'])


class OtherFirmware(Checks):
    """Values some firmware has: recorded as they are, and apply and restore go through."""

    def cycle(self, name):
        r = run('root.sh ' + name)
        self.assertCode(r['apply'], 0, 'apply')
        self.assertCode(r['restore'], 0, 'restore')
        self.assertEqual(r['restored'], r['initial'])
        return r

    def test_an_empty_home_key(self):
        r = self.cycle('a firmware with an empty startup key')
        self.assertIn('home db/appfw/startup_appid \n', r['original'])

    def test_a_missing_preference_key_is_left_alone(self):
        r = self.cycle('a TV without one preference key')
        self.assertIn('pref %s unset\n' % PREFS[1][0], r['original'])
        self.assertIsNone(r['applied']['prefs'][PREFS[1][0]])

    def test_preload_as_json(self):
        for name, recorded, off in (('a JSON boolean', 'json:true', '"preloadByCountry":false'),
                                    ('a JSON number', 'json:1', '"preloadByCountry":0')):
            with self.subTest(name):
                r = self.cycle('preloadByCountry as ' + name)
                self.assertIn('preload - %s\n' % recorded, r['original'])
                self.assertIn(off, dict(r['applied']['was'])['RESERVED_18'])


class VconfFormats(Checks):
    """vconftool shows types as Boolean/String and bools as True/False on the tested Frame, lower-case elsewhere."""

    def test_restore_puts_bools_back_as_the_tv_shows_them(self):
        r = run('vconf tv format')
        self.assertEqual(r['shown'], '%s, value = True (Boolean)\n' % VOICE)
        self.assertIn('pref %s True\n' % VOICE, r['original'])
        self.assertCode(r['apply'], 0, 'apply')
        self.assertEqual(r['applied']['prefs'][VOICE], '0')
        self.assertCode(r['restore'], 0, 'restore')
        self.assertNotIn('SKIPPED', r['restore'].output)
        self.assertIn('OK: privacy restore\n', r['restore'].out)
        self.assertEqual(r['restored'], r['initial'])

    def test_a_failed_write_in_that_form_is_not_ok(self):
        r = run('vconf tv format, write fails')
        self.assertCode(r['restore'], 1, 'restore')
        self.assertIn('NOT OK: privacy restore', r['restore'].err)
        self.assertIn('FAILED: writing %s failed' % VOICE, r['restore'].err)
        self.assertEqual(r['restored']['prefs'][VOICE], '0')

    def test_the_lower_case_form_still_works(self):
        r = run('vconf plain format')
        self.assertIn('(bool)', r['shown'])
        self.assertIn('pref %s 1\n' % VOICE, r['original'])
        self.assertCode(r['restore'], 0, 'restore')
        self.assertNotIn('SKIPPED', r['restore'].output)
        self.assertEqual(r['restored'], r['initial'])


class StepC(Checks):
    def test_a_unit_that_was_off_stays_off(self):
        r = run('root.sh a step C unit off before apply')
        self.assertEqual(r['applied']['units'][MASKS[2]], ('inactive', 'masked-runtime'))
        self.assertCode(r['restore'], 0, 'restore')
        self.assertEqual(r['restored']['units'][MASKS[2]], ('inactive', 'disabled'))
        self.assertEqual(r['restored'], r['initial'])

    def test_restore_follows_what_apply_masked(self):
        r = run('root.sh step C list shorter at restore')
        self.assertCode(r['restore'], 0, 'restore')
        self.assertEqual(r['restored']['units'], r['initial']['units'])


class LeftOnTheMac(Checks):
    def test_no_temporary_files_after_a_killed_run(self):
        r = run('root.sh restore killed, then again')
        self.assertEqual(r['restore'].code, -9)
        self.assertCode(r['restore again'], 0, 'restore again')
        self.assertEqual(r['restored'], r['initial'])
        self.assertEqual([n for n in r['work files'] if n.startswith(('step-', 'tv-'))], [])

    def test_a_differing_mac_copy_is_in_the_summary(self):
        r = run('root.sh apply, the Mac has another copy')
        self.assertIn('Copy on this Mac: differs', self.summary(r['apply']))


class ApplyRunsEveryStep(Checks):
    def test_an_app_the_tv_lacks_does_not_stop_home_and_step_c(self):
        r = run('root.sh apply, an app the TV lacks')
        self.assertCode(r['apply'], 0, 'apply')
        self.assertIn('app %s missing' % APPS[0], r['original'])
        self.assertEqual(r['applied']['home main'], FRAME_TV)
        for unit in MASKS:
            self.assertEqual(r['applied']['units'][unit], ('inactive', 'masked-runtime'), unit)
        self.assertCode(r['restore'], 0, 'restore')
        self.assertEqual(r['restored'], r['initial'])

    def test_a_failed_step_does_not_stop_the_others(self):
        for script in ('privacy.sh', 'home.sh'):
            with self.subTest(script):
                r = run('root.sh apply, %s fails' % script)
                self.assertCode(r['apply'], 1, 'apply')
                self.assertEqual([c[1] for c in r['apply calls'] if c[0] == 'exec' and c[1].endswith(' apply')],
                                 ['%s apply' % s for s in SCRIPTS])
                summary = self.summary(r['apply'])
                self.assertIn('%s: NOT OK' % TITLES[script], summary)
                for unit in MASKS:
                    self.assertEqual(r['applied']['units'][unit], ('inactive', 'masked-runtime'), unit)
                if script == 'privacy.sh':
                    self.assertEqual(r['applied']['home main'], FRAME_TV)
                else:
                    self.assertEqual({r['applied']['apps'][a] for a in APPS}, {OFF})


class EveryWriteIsChecked(Checks):
    def test_a_failed_or_lost_write_is_not_ok(self):
        for name, (script, action, _, _) in WRITES.items():
            with self.subTest(name):
                r = run(name)['result']
                self.assertCode(r, 1, name)
                self.assertIn('NOT OK: %s %s' % (script[:-3], action), r.err)
                self.assertNotIn('OK: %s %s' % (script[:-3], action), r.out)

    def test_a_bad_check_stops_the_write(self):
        r = run('registry check fails before writing')
        self.assertEqual([w for w in r['writes'] if w[0] == 'sqlite3' and 'pkgmgr' in ' '.join(w)], [])
        self.assertEqual(r['after']['registry'], r['initial']['registry'])
        r = run('preload check fails before writing')
        self.assertEqual(r['after']['preload'], 'true')

    def test_one_failed_write_does_not_stop_the_rest_of_its_step(self):
        r = run('preference write fails in restore')
        initial, after = r['initial'], r['after']
        self.assertEqual(after['registry'], initial['registry'])
        for key, _, _ in PREFS:
            if key != TV_PLUS:
                self.assertEqual(after['prefs'][key], initial['prefs'][key], key)
        self.assertEqual(after['marker files'], initial['marker files'])
        r = run('start fails in restore')
        self.assertEqual(r['after']['registry'], r['initial']['registry'])
        self.assertEqual(r['after']['units'][STOPS[1][0]], ('active', 'enabled'))


class OriginalsComplete(Checks):
    def test_nothing_is_recorded_unless_every_value_was_read(self):
        for name in NOT_RECORDED:
            with self.subTest(name):
                r = run('record, ' + name)
                self.assertCode(r['result'], 1, name)
                self.assertIsNone(r['original'], name)
                if name != 'killed halfway':
                    self.assertIn('nothing recorded', r['result'].err)

    def test_a_record_that_could_be_ours_is_refused_with_the_reason(self):
        self.assertIn('Home already opens Frame TV', run('record, Home already on Frame TV')['result'].err)
        self.assertIn('already off', run('record, every app already off')['result'].err)

    def test_a_read_error_is_recorded_once_it_reads(self):
        for name in ('an app read error', 'a preference read error', 'killed halfway'):
            with self.subTest(name):
                r = run('record, ' + name)
                self.assertCode(r['again'], 0, name)
                self.assertEqual(r['original again'], r['old record'])

    def test_the_record_keeps_its_format_and_is_never_rewritten(self):
        r = run('record')
        self.assertEqual(r['original'], r['old record'])
        self.assertIn('already recorded', r['again'].out)
        self.assertEqual(r['original again'], r['original'])

    def test_the_mac_copy_is_never_overwritten(self):
        r = run('root.sh apply, the Mac has another copy')
        self.assertCode(r['apply'], 0, 'apply')
        self.assertEqual(r['mac copy'], 'an older copy\n')
        self.assertEqual(len(r['mac files']), 2, r['mac files'])
        self.assertRegex(r['mac files'][0], r'^original-\d{8}-\d{6}\.txt$')
        self.assertEqual(r['mac extra'], [r['original']])
        self.assertIn('differ from the copy on this Mac', r['apply'].output)
        # Applied again: still the first copy, and no second dated one.
        self.assertCode(r['apply again'], 0, 'apply again')
        self.assertEqual(r['mac copy again'], 'an older copy\n')
        self.assertEqual(r['mac files again'], r['mac files'])

    def test_no_change_without_a_copy_on_the_mac(self):
        r = run('root.sh apply, the copy to the Mac fails')
        self.assertCode(r['apply'], 1, 'apply')
        self.assertEqual([c[1] for c in r['apply calls'] if c[0] == 'exec' and c[1].endswith(' apply')], [])
        self.assertIsNone(r['mac copy'])
        self.assertSame(r['applied'], r['initial'])

    def test_a_new_copy_on_the_mac(self):
        r = run('root.sh normal')
        self.assertEqual(r['mac copy'], r['original'])
        self.assertEqual(r['mac files'], ['original.txt'])


class FollowsTheRecord:
    shell = None

    def r(self, fn):
        return run('%s %s' % (fn.__name__, self.shell))

    def test_restore_follows_the_record_not_todays_lists(self):
        r = self.r(lists_changed)
        for s, result in list(r['apply'].items()) + list(r['restore'].items()):
            self.assertCode(result, 0, s)
        self.assertSame(r['restored'], r['initial'])

    def test_a_stop_no_longer_on_the_list_is_undone(self):
        r = self.r(retired_stop)
        self.assertCode(r['apply'], 0, 'apply')
        self.assertIn(RETIRED[1], r['applied']['marker files'])
        self.assertIn(RETIRED[0], r['status'].out)   # status shows it too
        self.assertCode(r['restore'], 0, 'restore')
        self.assertNotIn(RETIRED[1], r['restored']['marker files'])
        self.assertEqual(r['restored']['units'][RETIRED[0]], ('active', 'enabled'))
        self.assertSame(r['restored'], r['initial'])

    def test_nothing_changes_without_a_usable_record(self):
        r = self.r(unusable_records)
        self.assertCode(r['apply'], 0, 'apply')
        for what in (VOICE, 'preloadByCountry', ADDED[0]):
            self.assertIn('SKIPPED: ' + what, r['apply'].err)
        self.assertIn('OK: privacy apply, 3 skipped', r['apply'].out)
        applied, initial = r['applied'], r['initial']
        self.assertEqual(applied['prefs'][VOICE], initial['prefs'][VOICE])
        self.assertEqual(applied['preload'], 'true')
        self.assertNotIn(ADDED[1], applied['marker files'])
        self.assertEqual(applied['prefs'][PRELAUNCH], '0')   # the rest is applied
        self.assertCode(r['restore'], 0, 'restore')
        self.assertSame(r['restored'], r['initial'])

    def test_a_unit_the_tv_lacks_is_left_alone(self):
        r = self.r(missing_mask_unit)
        for action in ('apply', 'restore'):
            self.assertCode(r[action], 0, action)
            self.assertIn('%s: not on this TV' % MASKS[0], r[action].output)
        self.assertNotIn(MASKS[0], r['applied']['units'])
        self.assertEqual(r['restored'], r['initial'])

    def test_a_missing_or_changed_app_is_reported_not_a_failure(self):
        r = self.r(app_changed_before_apply)
        self.assertCode(r['apply'], 0, 'apply')
        self.assertIn('SKIPPED: %s' % APPS[1], r['apply'].err)
        self.assertIn('%s: not on this TV' % APPS[0], r['apply'].output)
        self.assertEqual(r['applied']['apps'][APPS[1]], 'false false true')
        self.assertEqual(r['applied']['apps'][APPS[3]], OFF)
        self.assertCode(r['restore'], 0, 'restore')
        self.assertEqual(r['restored']['registry'], r['initial']['registry'])

    def test_a_record_from_the_earlier_originals_sh_still_works(self):
        r = self.r(upgrade)
        self.assertIn('already recorded', r['originals'].out)
        self.assertEqual(r['original'], r['record'])
        for action in ('apply', 'restore'):
            for s, result in r[action].items():
                self.assertCode(result, 0, '%s %s' % (s, action))
        self.assertIn('SKIPPED: %s' % APPS[2], r['apply']['privacy.sh'].err)   # recorded 'missing': left on
        self.assertEqual(r['applied']['apps'][APPS[2]], r['initial']['apps'][APPS[2]])
        self.assertEqual(r['applied']['apps'][APPS[3]], OFF)
        self.assertEqual(r['restored'], r['initial'])


class FollowsTheRecordSh(FollowsTheRecord, Checks):
    shell = '/bin/sh'


class FollowsTheRecordDash(FollowsTheRecord, Checks):
    shell = roottv.DASH or 'dash'


if __name__ == '__main__':
    unittest.main()
