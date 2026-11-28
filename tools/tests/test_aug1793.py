"""AUG-1793: the optional service and the signing can't stop the install.

1. install.py: a TV that turns the service down gets a warning, and the app is installed anyway.
2. build.py: FrameTVService.tpk is put in place only when it carries the author certificate of the signed
   FrameTV.wgt; signing that fails, or that keeps Samsung's test certificate, leaves no .tpk at all.
3. sign() gets the package as an argument (mockups/build_tv.py signs its own package, not FrameTV.wgt).
4. get-tools.sh: the tools are put in place only when everything was fetched.

Fakes only, all on this Mac: an SDB peer on 127.0.0.1 (from test_aug1785), a `tizen` and a `dotnet` that are small
scripts, a `brew` that names a fake Java, and an HTTP server on 127.0.0.1 in place of Samsung's package server.
"""
import contextlib
import hashlib
import http.server
import importlib.util
import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from unittest import mock

sys.dont_write_bytecode = True

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
sys.path.insert(0, os.path.join(ROOT, 'tizen'))
import build  # noqa: E402
import test_aug1785 as base  # noqa: E402  (the fake TV)

GET_TOOLS = os.path.join(ROOT, 'tizen', 'get-tools.sh')
CERT = '<Signature xmlns="http://www.w3.org/2000/09/xmldsig#"><KeyInfo><X509Data><X509Certificate>%s' \
       '</X509Certificate></X509Data></KeyInfo></Signature>'

# Stands in for Samsung's `tizen package -t KIND -s PROFILE -o OUT -- PACKAGE`. The certificate it signs with is named
# after the profile. FAKE_<KIND> says what it does: good (signs), keep (exits 0 and hands the package back as it came,
# as the real one does when it can't find the profile), fail (exits 1).
FAKE_TIZEN = '''#!/usr/bin/env python3
import os, sys, zipfile
a = sys.argv[1:]
kind, profile, out, package = a[a.index('-t') + 1], a[a.index('-s') + 1], a[a.index('-o') + 1], a[-1]
mode = os.environ.get('FAKE_' + kind.upper(), 'good')
if mode == 'fail':
    print('profile not found'); sys.exit(1)
target = os.path.join(out, os.path.basename(package))
with zipfile.ZipFile(package) as src, zipfile.ZipFile(target, 'w') as dst:
    for n in src.namelist():
        if mode == 'keep' or n not in ('author-signature.xml', 'signature1.xml'):
            dst.writestr(n, src.read(n))
    if mode == 'good':
        dst.writestr('author-signature.xml', %r %% ('CERT-' + profile))
        dst.writestr('signature1.xml', '<Signature/>')
'''

# Stands in for `dotnet build -c Release`: a .tpk signed with the SDK's bundled test certificate.
FAKE_DOTNET = '''#!/usr/bin/env python3
import os, zipfile
os.makedirs('bin/Release', exist_ok=True)
with zipfile.ZipFile('bin/Release/org.frametv.service-1.0.0.tpk', 'w') as z:
    z.writestr('tizen-manifest.xml', '<manifest/>')
    z.writestr('author-signature.xml', %r %% 'CERT-TEST')
    z.writestr('signature1.xml', '<Signature/>')
'''


def script(path, text):
    with open(path, 'w') as f:
        f.write(text)
    os.chmod(path, 0o755)
    return path


def zipped(path, files):
    with zipfile.ZipFile(path, 'w') as z:
        for name, data in files.items():
            z.writestr(name, data)


class Signing(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.tizen = script(os.path.join(self.dir, 'tizen'), FAKE_TIZEN % (CERT,))
        self.dotnet = script(os.path.join(self.dir, 'dotnet'), FAKE_DOTNET % (CERT,))
        self.wgt = os.path.join(self.dir, 'FrameTV.wgt')
        self.tpk = os.path.join(self.dir, 'FrameTVService.tpk')
        env = mock.patch.dict(os.environ, {'FAKE_WGT': 'good', 'FAKE_TPK': 'good'})
        env.start()
        self.addCleanup(env.stop)
        for name, value in (('WGT', self.wgt), ('TPK', self.tpk)):
            p = mock.patch.object(build, name, value)
            p.start()
            self.addCleanup(p.stop)
        for name, value in (('tizen_cli', lambda: self.tizen), ('dotnet', lambda: self.dotnet)):
            p = mock.patch.object(build, name, value)
            p.start()
            self.addCleanup(p.stop)
        zipped(self.wgt, {'config.xml': '<widget/>'})
        build.sign('ours', self.wgt)   # FrameTV.wgt, signed first, as build() does

    def service(self):
        """(exit message or None, what build_service printed)."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                build.build_service('ours')
                return None
            except SystemExit as e:
                return str(e.code)

    def test_a_service_signed_with_our_certificate_is_put_in_place_for_the_owner_only(self):
        self.assertIsNone(self.service())
        with zipfile.ZipFile(self.tpk) as z:
            self.assertIn('CERT-ours', z.read('author-signature.xml').decode())
        self.assertEqual(stat.S_IMODE(os.stat(self.tpk).st_mode), 0o600)

    def test_a_signing_that_keeps_samsungs_test_certificate_puts_nothing_in_place(self):
        os.environ['FAKE_TPK'] = 'keep'
        message = self.service()
        self.assertIsNotNone(message)
        self.assertIn('certificate', message)
        self.assertFalse(os.path.exists(self.tpk))

    def test_a_failed_signing_puts_nothing_in_place(self):
        os.environ['FAKE_TPK'] = 'fail'
        message = self.service()
        self.assertIn('didn\'t sign', message)
        self.assertFalse(os.path.exists(self.tpk))

    def test_an_older_service_does_not_stay_when_the_new_one_fails(self):
        with open(self.tpk, 'wb') as f:
            f.write(b'from an earlier build')
        os.environ['FAKE_TPK'] = 'keep'
        self.assertIsNotNone(self.service())
        self.assertFalse(os.path.exists(self.tpk))

    def test_an_unsigned_app_is_no_reference(self):
        zipped(self.wgt, {'config.xml': '<widget/>'})   # no author-signature.xml to compare with
        self.assertIsNotNone(self.service())
        self.assertFalse(os.path.exists(self.tpk))

    def test_the_package_is_signed_in_place_only_when_signed(self):
        zipped(self.wgt, {'config.xml': '<widget/>'})
        os.environ['FAKE_WGT'] = 'keep'
        with self.assertRaises(SystemExit):
            build.sign('ours', self.wgt)
        with zipfile.ZipFile(self.wgt) as z:
            self.assertEqual(z.namelist(), ['config.xml'])

    def test_sign_takes_the_package_it_is_given_not_frame_tvs(self):
        other = os.path.join(self.dir, 'Other.wgt')
        zipped(other, {'config.xml': '<widget/>'})
        with open(self.wgt, 'rb') as f:
            before = f.read()
        build.sign('mockup', other)
        with zipfile.ZipFile(other) as z:
            self.assertIn('CERT-mockup', z.read('author-signature.xml').decode())
        with open(self.wgt, 'rb') as f:
            self.assertEqual(f.read(), before)


class Mockups(unittest.TestCase):
    def test_build_tv_signs_its_own_package_and_leaves_frame_tvs_alone(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        # A mockups folder with the little it needs, and a FrameTV.wgt that stands for the real one.
        here = os.path.join(d, 'mockups')
        for sub in ('shared', 'data', os.path.join('img', 'a')):
            os.makedirs(os.path.join(here, sub))
        for name in ('index.html', 'home.html', os.path.join('data', 'snapshot.js'), os.path.join('shared', 's.js'),
                     os.path.join('img', 'a', 'a.png')):
            with open(os.path.join(here, name), 'w') as f:
                f.write('x')
        frame = os.path.join(d, 'FrameTV.wgt')
        zipped(frame, {'config.xml': '<widget/>'})
        spec = importlib.util.spec_from_file_location('frametv_test_build_tv_1793',
                                                      os.path.join(ROOT, 'mockups', 'build_tv.py'))
        tv = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tv)
        cli = script(os.path.join(d, 'tizen'), FAKE_TIZEN % (CERT,))
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, {'FAKE_WGT': 'good'}))
            stack.enter_context(mock.patch.object(build, 'WGT', frame))
            stack.enter_context(mock.patch.object(build, 'tizen_cli', lambda: cli))
            stack.enter_context(mock.patch.object(tv, 'HERE', here))
            stack.enter_context(mock.patch.object(tv, 'WGT', os.path.join(here, 'KinoMockup.wgt')))
            stack.enter_context(mock.patch.object(sys, 'argv', ['build_tv.py', '--sign', 'mockup']))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            try:
                tv.main()
            except SystemExit as e:
                self.fail('build_tv stopped: %s' % e)
        with zipfile.ZipFile(os.path.join(here, 'KinoMockup.wgt')) as z:
            self.assertIn('author-signature.xml', z.namelist())
        self.assertEqual(zipfile.ZipFile(frame).namelist(), ['config.xml'])   # Frame TV's own is as it was


class Service(base.Case):
    """install.py with a FrameTVService.tpk and a TV that turns it down."""

    def tv(self, service='install completed', **kw):
        shell = base.FakeTV.shell

        class Fake(base.FakeTV):
            def shell(self, conn, mine, theirs, command):
                if command.startswith('0 vd_appinstall org.frametv.service'):
                    self.commands.append(command)
                    conn.sendall(base.packet(b'WRTE', mine, theirs, service.encode() + b'\nspend time\n'))
                    conn.sendall(base.packet(b'CLSE', mine, theirs))
                else:
                    shell(self, conn, mine, theirs, command)

        tv = Fake(**kw)
        tv.start()
        self.addCleanup(tv.stop)
        return tv

    def setUp(self):
        super().setUp()
        with open(self.tpk, 'wb') as f:
            f.write(b'fake service')

    def installed_app(self, tv):
        return any(c.startswith('0 vd_appinstall FrameTVapp ') for c in tv.commands)

    def test_a_tv_that_turns_the_service_down_still_gets_the_app(self):
        tv = self.tv(service='install failed: unsupported api-version')
        code, out = self.run_install(tv)
        self.assertEqual(code, 0, out)
        self.assertTrue(self.installed_app(tv), tv.commands)
        self.assertIn('Warning: the TV didn\'t install the service', out)
        self.assertIn('unsupported api-version', out)
        self.assertIn('Installed and open on the TV.', out)
        self.assertEqual(tv.files, {})   # both copies removed again

    def test_a_service_from_another_certificate_says_how_to_get_rid_of_it(self):
        tv = self.tv(service='install failed: different certificate')
        code, out = self.run_install(tv)
        self.assertEqual(code, 0, out)
        self.assertTrue(self.installed_app(tv))
        self.assertIn('--uninstall', out)

    def test_a_tv_that_refuses_the_command_still_gets_the_app(self):
        tv = self.tv(refuse=('org.frametv.service',))
        code, out = self.run_install(tv)
        self.assertEqual(code, 0, out)
        self.assertTrue(self.installed_app(tv))
        self.assertIn('Warning: the TV didn\'t install the service', out)

    def test_a_service_that_installs_is_not_warned_about(self):
        tv = self.tv()
        code, out = self.run_install(tv)
        self.assertEqual(code, 0, out)
        self.assertNotIn('Warning', out)
        self.assertTrue(any(c.startswith('0 vd_appinstall org.frametv.service') for c in tv.commands))

    def test_the_app_failing_is_still_an_error(self):
        tv = self.tv(service='install failed', install_text=b'install failed\nspend time\n')
        code, out = self.run_install(tv)
        self.assertIn('didn\'t finish installing', code)


class Dropping(base.Case):
    """The connection to the TV drops while the service is being installed; the reconnect meets `after` (a device name)."""

    after = None

    def setUp(self):
        super().setUp()
        with open(self.tpk, 'wb') as f:
            f.write(b'fake service')

    def installed_app(self, tv):
        return any(c.startswith('0 vd_appinstall FrameTVapp ') for c in tv.commands)

    def tv(self, **kw):
        test = self
        shell = base.FakeTV.shell

        class Fake(base.FakeTV):
            def shell(self, conn, mine, theirs, command):
                if command.startswith('0 vd_appinstall org.frametv.service'):
                    self.commands.append(command)
                    if test.after:
                        self.device = test.after
                    raise ConnectionError('dropped')   # the connection is closed, the TV listens again
                shell(self, conn, mine, theirs, command)

        tv = Fake(**kw)
        tv.start()
        self.addCleanup(tv.stop)
        return tv

    def test_a_connection_that_drops_during_the_service_is_made_again_and_the_app_goes_on(self):
        tv = self.tv()
        code, out = self.run_install(tv)
        self.assertEqual(code, 0, out)
        self.assertTrue(self.installed_app(tv), tv.commands)
        self.assertIn('Warning: the TV didn\'t install the service', out)
        self.assertIn('Installed and open on the TV.', out)
        self.assertEqual(tv.files, {})   # both copies removed over the new connection

    def test_another_tv_on_the_new_connection_gets_nothing(self):
        self.after = b'OTHER-MODEL'
        tv = self.tv()
        code, out = self.run_install(tv)
        self.assertIsInstance(code, str)
        self.assertIn('OTHER-MODEL', code)
        self.assertFalse(self.installed_app(tv))
        self.assertNotIn(base.STAGING + 'FrameTV.wgt', tv.pushed)
        self.assertEqual([c for c in tv.commands if c.startswith('rm')], [])   # not even a clean-up on a stranger

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        site = self.server.site
        data = site['files'].get(self.path)
        if data is None:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        if self.path in site['cut']:   # the connection dies half-way through
            self.wfile.write(data[:len(data) // 2])
            self.wfile.flush()
            self.connection.close()
            return
        self.wfile.write(data)


class GetTools(unittest.TestCase):
    PACKAGES = ['new-common-cli', 'certificate-generator', 'sdk-utils', 'sdk-utils-core']

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.tree = os.path.join(self.dir, 'frame-tv')
        os.makedirs(os.path.join(self.tree, 'tizen'))
        shutil.copy(GET_TOOLS, os.path.join(self.tree, 'tizen', 'get-tools.sh'))
        os.makedirs(os.path.join(self.tree, 'dotnet'))
        script(os.path.join(self.tree, 'dotnet', 'dotnet'), '#!/bin/sh\n')   # .NET is "there", not what's tested
        # A brew that names a fake Java 17.
        jdk = os.path.join(self.dir, 'jdk')
        os.makedirs(os.path.join(jdk, 'libexec', 'openjdk.jdk', 'Contents', 'Home', 'bin'))
        script(os.path.join(jdk, 'libexec', 'openjdk.jdk', 'Contents', 'Home', 'bin', 'java'), '#!/bin/sh\n')
        self.bin = os.path.join(self.dir, 'bin')
        os.makedirs(self.bin)
        script(os.path.join(self.bin, 'brew'), '#!/bin/sh\necho %s\n' % jdk)
        # What Samsung's server would hold.
        self.files, self.cut = {}, set()
        listing = []
        for name in self.PACKAGES:
            path = '/%s.zip' % name
            data = io.BytesIO()
            with zipfile.ZipFile(data, 'w') as z:
                z.writestr('data/%s.txt' % name, name * 1000)
                if name == 'new-common-cli':
                    z.writestr('data/tools/ide/bin/tizen', '#!/bin/sh\necho "fake tizen version 1"\n')
                    z.writestr('data/tools/ide/bin/tizen.sh', '#!/bin/sh\n')
            self.files[path] = data.getvalue()
            listing.append('Package : %s\nPath : %s\nSHA256 : %s\n' % (name, path,
                                                                       hashlib.sha256(data.getvalue()).hexdigest()))
        self.files['/pkg_list_macos-64'] = '\n'.join(listing).encode()
        # get-tools.sh checks the pins in the script; the fakes' own are given in a test-only pins file (AUG-1794).
        self.pins = os.path.join(self.dir, 'pins.txt')
        with open(self.pins, 'w') as f:
            f.write(''.join('%s /%s.zip %s\n' % (n, n, hashlib.sha256(self.files['/%s.zip' % n]).hexdigest())
                            for n in self.PACKAGES))
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.site = {'files': self.files, 'cut': self.cut}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = 'http://127.0.0.1:%d' % self.server.server_port

    def run_script(self):
        env = {'PATH': self.bin + ':/usr/bin:/bin', 'HOME': self.dir, 'TIZEN_REPO': self.url,
               'DOTNET_INSTALL_URL': self.url + '/dotnet-install.sh', 'no_proxy': '127.0.0.1', 'TIZEN_PINS_FILE': self.pins}
        run = subprocess.run(['/bin/zsh', os.path.join(self.tree, 'tizen', 'get-tools.sh')], env=env,
                             capture_output=True, text=True, timeout=60)
        return run.returncode, run.stdout + run.stderr

    @property
    def tools(self):
        return os.path.join(self.tree, 'tizen-studio')

    def test_a_run_that_is_cut_off_leaves_no_tools_and_the_next_one_gets_them(self):
        self.cut.add('/sdk-utils.zip')
        code, out = self.run_script()
        self.assertNotEqual(code, 0, out)
        self.assertFalse(os.path.exists(os.path.join(self.tools, 'tools', 'ide', 'bin', 'tizen')), out)
        self.assertFalse(os.path.exists(self.tools), out)
        self.assertEqual(sorted(os.listdir(self.tree)), ['dotnet', 'tizen'], out)   # no half-built folder either
        self.cut.clear()
        code, out = self.run_script()
        self.assertEqual(code, 0, out)
        self.assertIn('fake tizen version 1', out)
        self.assertTrue(os.access(os.path.join(self.tools, 'tools', 'ide', 'bin', 'tizen'), os.X_OK))
        self.assertTrue(os.path.exists(os.path.join(self.tools, 'sdk.info')))
        for name in self.PACKAGES:
            self.assertTrue(os.path.exists(os.path.join(self.tools, name + '.txt')), name)
        self.assertEqual(sorted(os.listdir(self.tree)), ['dotnet', 'tizen', 'tizen-studio'])   # nothing else left

    def test_a_package_that_fails_its_checksum_leaves_no_tools(self):
        self.files['/sdk-utils-core.zip'] += b'x'
        code, out = self.run_script()
        self.assertNotEqual(code, 0, out)
        self.assertIn('checksum', out)
        self.assertFalse(os.path.exists(self.tools))

    def test_a_folder_an_older_run_left_half_done_is_replaced(self):
        os.makedirs(os.path.join(self.tools, 'tools', 'ide', 'bin'))
        script(os.path.join(self.tools, 'tools', 'ide', 'bin', 'tizen'), '#!/bin/sh\necho broken\n')   # but no sdk.info
        code, out = self.run_script()
        self.assertEqual(code, 0, out)
        self.assertIn('fake tizen version 1', out)
        self.assertTrue(os.path.exists(os.path.join(self.tools, 'sdk.info')))

    def test_finished_tools_are_left_alone(self):
        self.assertEqual(self.run_script()[0], 0)
        self.cut.update(self.files)   # a second run must not fetch anything
        code, out = self.run_script()
        self.assertEqual(code, 0, out)
        self.assertIn('already in', out)

    def test_a_dotnet_that_does_not_come_only_warns(self):
        os.remove(os.path.join(self.tree, 'dotnet', 'dotnet'))   # nothing at /dotnet-install.sh: 404
        code, out = self.run_script()
        self.assertEqual(code, 0, out)
        self.assertIn('Warning: .NET 6 didn\'t come', out)
        self.assertTrue(os.path.exists(os.path.join(self.tools, 'sdk.info')))


if __name__ == '__main__':
    unittest.main()
