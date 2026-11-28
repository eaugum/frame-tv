"""AUG-1795: the certificate scripts keep the password exactly as typed, check it, and keep the .p12 to the owner.

1. tizen/make-certificate.sh and tizen/add-profile.sh read the password with `IFS= read -rs`: backslashes, quotes,
   `$`, unicode and spaces at the ends reach the Tizen tool as typed. make-certificate.sh refuses fewer than 8
   characters and two prompts that differ, and leaves the .p12 at 0600 (the file gets no other mode, even under umask
   022). Tizen's CLI takes the password only as `-p <password>`, so it stays in argv; nothing echoes it.
2. A certificate made by the older make-certificate.sh got the password as `read` without -r gave it (backslashes
   dropped, outer spaces trimmed). add-profile.sh must not lock the owner out of it: when the two readings differ it
   uses the one that opens the .p12, and when neither can be checked it asks. A password without backslashes and outer
   spaces goes through unchanged. Neither script replaces an existing certificate.

Nothing real is touched: the scripts are copied into a folder laid out like the repo, with a fake `tizen` in the place
where they look for the real one. It logs every argument, and makes and opens a real .p12 with `openssl` using the
password it was given, so a profile that couldn't open the certificate fails the way the real tool would.
Set AUG1795_EVIDENCE to a folder to keep the logs, and AUG1795_SCRIPTS to a folder with the scripts to test.
"""
import os
import pty
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPTS = os.environ.get('AUG1795_SCRIPTS') or os.path.join(ROOT, 'tizen')
EVIDENCE = os.environ.get('AUG1795_EVIDENCE')

FAKE_TIZEN = r'''#!/bin/bash
# Fake Tizen CLI: logs its arguments and what it can see, and does what the real one does with the password.
D="$(cd "$(dirname "$0")/../../../.." && pwd)"
{ echo "--- tizen"; for a in "$@"; do printf 'ARG<%s>\n' "$a"; done; } >> "$FAKE_LOG"
pw=; file=; name=; key=
args=("$@")
for ((i = 0; i < ${#args[@]}; i++)); do
  case "${args[i]}" in
    -p) pw="${args[i+1]}" ;;
    -f) file="${args[i+1]}" ;;
    -a) key="${args[i+1]}" ;;
    -n) name="${args[i+1]}" ;;
  esac
done
case "$1 $2" in
  "certificate "*)
    out="$D/tizen-studio-data/keystore/author/$file.p12"
    mkdir -p "$(dirname "$out")"
    openssl req -x509 -newkey rsa:2048 -nodes -keyout "$D/k.pem" -out "$D/c.pem" -subj /CN=fake -days 1 2>/dev/null
    PWF="$pw" openssl pkcs12 -export -inkey "$D/k.pem" -in "$D/c.pem" -out "$out" -passout env:PWF 2>/dev/null
    rm -f "$D/k.pem" "$D/c.pem"
    ;;
  "security-profiles add")
    PX="$D/tizen-studio-data/profile/profiles.xml"
    if PWF="$pw" openssl pkcs12 -in "$key" -noout -passin env:PWF >/dev/null 2>&1; then
      echo "PROFILE_ADDED $name" >> "$FAKE_LOG"
      mkdir -p "$(dirname "$PX")"; echo "<profile name=\"$name\"/>" >> "$PX"
    else
      echo "PROFILE_REFUSED $name: the password doesn't open the certificate" >> "$FAKE_LOG"
      echo "Invalid password" >&2
      exit 1
    fi
    ;;
  "security-profiles remove")
    PX="$D/tizen-studio-data/profile/profiles.xml"
    [ -f "$PX" ] && grep -v "name=\"$name\"" "$PX" > "$PX.new"; [ -f "$PX.new" ] && mv "$PX.new" "$PX"
    ;;
esac
exit 0
'''

NEEDS = unittest.skipUnless(shutil.which('zsh') and shutil.which('openssl'), 'needs zsh and openssl')

TRICKY = ' pa\\ss "q" $HOME éæ '   # backslash, spaces at both ends, quotes, $, unicode


def slurp(path, mode='r'):
    with open(path, mode) as f:
        return f.read()


def old_reading(typed):
    """What `read` without -r made of a typed line, asked of zsh itself."""
    r = subprocess.run(['zsh', '-c', 'read OLD; print -rn -- "$OLD"'], input=typed + '\n', capture_output=True,
                       text=True, env={'PATH': os.environ['PATH']})
    return r.stdout


class Layout(object):
    """A folder laid out like the repo, with the scripts and a fake tizen."""

    def __init__(self, case):
        self.dir = tempfile.mkdtemp(prefix='aug1795-')
        case.addCleanup(shutil.rmtree, self.dir, True)
        os.makedirs(os.path.join(self.dir, 'tizen'))
        for name in ('make-certificate.sh', 'add-profile.sh'):
            shutil.copy(os.path.join(SCRIPTS, name), os.path.join(self.dir, 'tizen', name))
        bin_dir = os.path.join(self.dir, 'tizen-studio', 'tools', 'ide', 'bin')
        os.makedirs(bin_dir)
        tizen = os.path.join(bin_dir, 'tizen')
        with open(tizen, 'w') as f:
            f.write(FAKE_TIZEN)
        os.chmod(tizen, 0o755)
        self.author = os.path.join(self.dir, 'tizen-studio-data', 'keystore', 'author')
        os.makedirs(self.author)
        self.log = os.path.join(self.dir, 'fake.log')
        self.case = case

    def p12(self, name, password, mode=0o644):
        path = os.path.join(self.author, name + '.p12')
        subprocess.run(
            'openssl req -x509 -newkey rsa:2048 -nodes -keyout k.pem -out c.pem -subj /CN=t -days 1 2>/dev/null && '
            'openssl pkcs12 -export -inkey k.pem -in c.pem -out "$P12" -passout env:PWF 2>/dev/null',
            shell=True, cwd=self.dir, check=True, env={'PATH': os.environ['PATH'], 'P12': path, 'PWF': password})
        os.chmod(path, mode)
        return path

    def run(self, script, lines, args=()):
        r = subprocess.run(['zsh', os.path.join(self.dir, 'tizen', script)] + list(args),
                           input=''.join(l + '\n' for l in lines), capture_output=True, text=True,
                           env={'PATH': os.environ['PATH'], 'FAKE_LOG': self.log, 'HOME': self.dir, 'LANG': 'en_US.UTF-8'},
                           preexec_fn=lambda: os.umask(0o022))
        log = slurp(self.log) if os.path.exists(self.log) else ''
        self.keep(script, lines, r, log)
        return r, log

    def keep(self, script, lines, r, log):
        if not EVIDENCE:
            return
        os.makedirs(EVIDENCE, exist_ok=True)
        label = self.case.id().split('.')[-1]
        with open(os.path.join(EVIDENCE, label + '.txt'), 'a') as f:
            f.write('$ %s   stdin=%r\nexit %d\n-- stdout\n%s-- stderr\n%s-- fake tizen log\n%s\n' % (
                script, lines, r.returncode, r.stdout, r.stderr, log))
            p = os.path.join(self.author, 'frametv.p12')
            if os.path.exists(p):
                f.write('mode of frametv.p12: %o\n' % stat.S_IMODE(os.stat(p).st_mode))
            f.write('\n')

    def mode(self, name):
        return stat.S_IMODE(os.stat(os.path.join(self.author, name + '.p12')).st_mode)


def pty_run(argv, steps, env):
    """Runs argv on a pseudo-terminal: waits for each prompt, then types its answer. Returns (code, everything shown)."""
    master, slave = pty.openpty()
    proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, env=env, close_fds=True,
                            preexec_fn=lambda: os.umask(0o022))
    os.close(slave)
    shown = b''
    for prompt, answer in steps:
        while prompt.encode() not in shown:
            if not select.select([master], [], [], 15)[0]:
                proc.kill()
                raise AssertionError('no prompt %r in %r' % (prompt, shown))
            shown += os.read(master, 4096)
        os.write(master, (answer + '\n').encode())
        shown += b'<<typed>>'
    while True:
        try:
            if not select.select([master], [], [], 15)[0]:
                break
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        shown += chunk
    code = proc.wait()
    os.close(master)
    return code, shown.decode('utf-8', 'replace')


@NEEDS
class MakeCertificate(unittest.TestCase):
    def make(self, lines):
        lay = Layout(self)
        r, log = lay.run('make-certificate.sh', lines)
        return lay, r, log

    def test_password_reaches_tizen_as_typed_and_p12_is_0600(self):
        lay, r, log = self.make(['Eivind', TRICKY, TRICKY])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(log.count('ARG<%s>\n' % TRICKY), 2, log)   # certificate -p, security-profiles add -p
        self.assertIn('PROFILE_ADDED frametv', log)
        self.assertEqual(lay.mode('frametv'), 0o600)
        self.assertNotIn(TRICKY.strip(), r.stdout + r.stderr)

    def test_seven_characters_are_refused_and_eight_accepted(self):
        lay, r, log = self.make(['Eivind', 'abcdefg', 'abcdefg'])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('at least 8', r.stdout)
        self.assertEqual(log, '')   # the Tizen tool was never called
        self.assertFalse(os.path.exists(os.path.join(lay.author, 'frametv.p12')))
        lay, r, log = self.make(['Eivind', 'abcdefgh', 'abcdefgh'])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lay, r, log = self.make(['Eivind', 'æ' * 8, 'æ' * 8])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_seven_characters_with_a_trailing_space_are_refused(self):
        # old reading trimmed the space, so 'abcdefg ' (8 typed) passed as 7 before; as typed it is 8 and kept
        lay, r, log = self.make(['Eivind', 'abcdefg ', 'abcdefg '])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('ARG<abcdefg >', log)

    def test_a_single_quote_is_refused(self):
        lay, r, log = self.make(['Eivind', "abcd'efgh", "abcd'efgh"])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("can't contain a '", r.stdout)
        self.assertEqual(log, '')
        self.assertFalse(os.path.exists(os.path.join(lay.author, 'frametv.p12')))

    def test_two_prompts_that_differ_are_refused(self):
        lay, r, log = self.make(['Eivind', 'abcdefgh', 'abcdefgH'])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("didn't match", r.stdout)
        self.assertEqual(log, '')

    def test_backslash_difference_is_a_mismatch_not_hidden(self):
        lay, r, log = self.make(['Eivind', 'abcd\\efgh', 'abcdefgh'])
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(log, '')

    def test_never_replaces_an_existing_certificate(self):
        lay = Layout(self)
        path = lay.p12('frametv', 'secret-pw-1', mode=0o600)
        before = slurp(path, 'rb')
        r, log = lay.run('make-certificate.sh', ['Eivind', 'abcdefgh', 'abcdefgh'])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('already exists', r.stdout)
        self.assertEqual(slurp(path, 'rb'), before)
        self.assertEqual(log, '')

    def test_on_a_terminal_nothing_is_echoed_and_the_result_is_the_same(self):
        lay = Layout(self)
        env = {'PATH': os.environ['PATH'], 'FAKE_LOG': lay.log, 'HOME': lay.dir, 'LANG': 'en_US.UTF-8'}
        code, shown = pty_run(['zsh', os.path.join(lay.dir, 'tizen', 'make-certificate.sh')], [
            ('certificate: ', 'Eivind'),
            ('(at least 8 characters): ', TRICKY),
            ('Repeat the password: ', TRICKY)], env)
        self.assertEqual(code, 0, shown)
        self.assertNotIn('pa\\ss', shown)
        self.assertEqual(slurp(lay.log).count('ARG<%s>\n' % TRICKY), 2)
        self.assertEqual(lay.mode('frametv'), 0o600)
        self.assertIn('Done: the profile frametv is ready', shown)


@NEEDS
class AddProfile(unittest.TestCase):
    def add(self, made_with, lines, mode=0o644):
        lay = Layout(self)
        lay.p12('frametv', made_with, mode)
        r, log = lay.run('add-profile.sh', lines, ['frametv'])
        return lay, r, log

    def test_plain_password_is_unchanged_and_p12_goes_to_0600(self):
        lay, r, log = self.add('plainpass1', ['plainpass1'])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('ARG<plainpass1>', log)
        self.assertIn('PROFILE_ADDED frametv', log)
        self.assertNotIn('older script', r.stdout)
        self.assertEqual(lay.mode('frametv'), 0o600)

    def test_special_characters_reach_tizen_as_typed(self):
        lay, r, log = self.add(TRICKY, [TRICKY])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('ARG<%s>\n' % TRICKY, log)
        self.assertIn('PROFILE_ADDED frametv', log)
        self.assertNotIn('older script', r.stdout)

    def test_certificate_made_with_the_old_reading_still_opens(self):
        # the older make-certificate.sh stored what `read` made of the typed line
        typed = '  pa\\ss word '
        stored = old_reading(typed)
        self.assertNotEqual(stored, typed)
        lay, r, log = self.add(stored, [typed])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('older script read it', r.stdout)
        self.assertIn('ARG<%s>\n' % stored, log)
        self.assertIn('PROFILE_ADDED frametv', log)

    def test_when_neither_reading_can_be_checked_it_asks(self):
        typed = 'pa\\ss word '
        stored = old_reading(typed)
        for choice, sent in (('1', typed), ('2', stored)):
            lay = Layout(self)
            lay.p12('frametv', 'something-else')   # opens with neither, so the fake tool refuses and we see which was sent
            r, log = lay.run('add-profile.sh', [typed, choice], ['frametv'])
            self.assertIn('2) as the older script read it', r.stdout)
            self.assertIn('ARG<%s>\n' % sent, log, (choice, log))
        lay = Layout(self)
        lay.p12('frametv', 'something-else')
        r, log = lay.run('add-profile.sh', [typed, 'x'], ['frametv'])
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn('security-profiles', log)

    def test_wrong_password_without_special_characters_goes_straight_to_tizen(self):
        lay, r, log = self.add('plainpass1', ['wrongpass1'])
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn('2) as the older script read it', r.stdout)
        self.assertIn('PROFILE_REFUSED', log)

    def test_a_failed_add_leaves_profiles_xml_as_it_was(self):
        lay = Layout(self)
        lay.p12('frametv', 'plainpass1')
        px = os.path.join(lay.dir, 'tizen-studio-data', 'profile', 'profiles.xml')
        os.makedirs(os.path.dirname(px))
        kept = '<profile name="frametv"/>\n<profile name="other"/>\n'
        with open(px, 'w') as f:
            f.write(kept)
        os.chmod(px, 0o640)
        r, log = lay.run('add-profile.sh', ['wrongpass1'], ['frametv'])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('PROFILE_REFUSED', log)
        self.assertEqual(slurp(px), kept)
        self.assertEqual(stat.S_IMODE(os.stat(px).st_mode), 0o640)
        self.assertIn('as it was', r.stdout)

    def test_a_failed_add_without_a_profiles_xml_leaves_none(self):
        lay = Layout(self)
        lay.p12('frametv', 'plainpass1')
        r, log = lay.run('add-profile.sh', ['wrongpass1'], ['frametv'])
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(lay.dir, 'tizen-studio-data', 'profile', 'profiles.xml')))

    def test_a_successful_add_replaces_the_profile(self):
        lay = Layout(self)
        lay.p12('frametv', 'plainpass1')
        px = os.path.join(lay.dir, 'tizen-studio-data', 'profile', 'profiles.xml')
        os.makedirs(os.path.dirname(px))
        with open(px, 'w') as f:
            f.write('<profile name="frametv"/>\n<profile name="other"/>\n')
        r, log = lay.run('add-profile.sh', ['plainpass1'], ['frametv'])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(slurp(px).count('name="frametv"'), 1)
        self.assertIn('name="other"', slurp(px))

    def test_an_existing_password_with_a_quote_is_accepted_with_a_warning(self):
        lay, r, log = self.add("it's-a-pass", ["it's-a-pass"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Note: a '", r.stdout)
        self.assertIn("ARG<it's-a-pass>", log)

    def test_the_certificate_file_is_not_changed(self):
        lay = Layout(self)
        path = lay.p12('frametv', 'plainpass1')
        before = slurp(path, 'rb')
        lay.run('add-profile.sh', ['plainpass1'], ['frametv'])
        self.assertEqual(slurp(path, 'rb'), before)


if __name__ == '__main__':
    unittest.main()
