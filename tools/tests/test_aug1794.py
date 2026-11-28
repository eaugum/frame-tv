"""AUG-1794: what the tools fetch, and what they build with, is fixed in the repo.

1. tizen/get-tools.sh and tools/root/root.sh fetch .NET SDK 6.0.428 as a named archive and unpack it only when it
   matches the SHA-512 pinned in both (no dotnet-install.sh); get-tools.sh takes the four Tizen packages from the paths
   and SHA-256 values pinned in it, not from the server's list.
2. The service's build (tizen/build.py) and root.sh's builds have their own Directory.Build.*, Directory.Packages.props
   and global.json, so one planted in a folder above isn't read.
3. root.sh stops when quiet-tizen isn't at the pinned commit.

Nothing leaves this Mac: a `curl` first on PATH logs every address it is given and fetches it from a server on
127.0.0.1 instead, under the same host and path. The archives are small fakes, so the copies of the scripts under test
pin the fakes' checksums in place of the real ones (and root.sh the fake repos' commits); the rest is the script as it
is. A fake `dotnet` looks for the files the dotnet host, MSBuild and NuGet read on the way up from a build, the way they
do it (the first one found; every NuGet.Config), and logs them. Set AUG1794_EVIDENCE to a folder to keep the logs.
"""
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import http.server
import unittest
import zipfile
from unittest import mock

sys.dont_write_bytecode = True

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
sys.path.insert(0, os.path.join(ROOT, 'tizen'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build  # noqa: E402
import test_aug1793 as t93  # noqa: E402  (its fake `tizen`, its server and its certificate text)

GET_TOOLS = os.path.join(ROOT, 'tizen', 'get-tools.sh')
ROOT_SH = os.path.join(ROOT, 'tools', 'root', 'root.sh')

# The pins, from Microsoft's releases.json for 6.0 and Samsung's pkg_list_macos-64 (27 Nov 2026).
DOTNET = {
    'arm64': ('https://builds.dotnet.microsoft.com/dotnet/Sdk/6.0.428/dotnet-sdk-6.0.428-osx-arm64.tar.gz',
              'b60e74b56efc5bdb05be9c954bca6fddbc6baa79213b120fd803c75252c54cf4'
              'a6f45255b532c18ceae8c4c1c2a60d2702309156f9ab1436bd71f68947c37215'),
    'x86_64': ('https://builds.dotnet.microsoft.com/dotnet/Sdk/6.0.428/dotnet-sdk-6.0.428-osx-x64.tar.gz',
               'ffd6d342cc700cad4fe8fd6a29896d55f8bd7f687f5c2ef9ae68449c3c1cee48'
               '97d2318505075bab2a92538e0db8605df13559923d861d9123ba59c5fb0e5bd2'),
}
TIZEN = 'https://download.tizen.org/sdk/tizenstudio/official'
PACKAGES = [
    ('new-common-cli', '/binary/new-common-cli_2.5.107_macos-64.zip',
     'dbc373fa7294ab747623f10660360069caca6f952f269615a8f43494e5868d95'),
    ('certificate-generator', '/binary/certificate-generator_0.1.4_macos-64.zip',
     'ca9e2c04423192e5cf42214c480c439af17999d6ff3331426937c39874e3a357'),
    ('sdk-utils', '/binary/sdk-utils_0.2.26_macos-64.zip',
     '975c317a400016e270cc6a9e64d0bc58471ee31f899a7d1e437efe4973099b2f'),
    ('sdk-utils-core', '/binary/sdk-utils-core_0.2.26_macos-64.zip',
     '526809359ad8eb327362d651c550598276736e641ad88ef74da8a5ddff9534b0'),
]
FP_COMMIT = 'dd6a31b663b9063fbeb5a2a2174d4a9be78c475c'
QT_COMMIT = 'cf518d7a9278dca7990e27756218258e44044a29'
FIRST_FOUND = ('Directory.Build.props', 'Directory.Build.targets', 'Directory.Build.rsp', 'Directory.Packages.props',
               'global.json')
PLANTED = 'PLANTED by someone else'
INSTALL_SH = '/dot.net/v1/dotnet-install.sh'   # what the old scripts fetched and ran

FAKE_CURL = r'''#!%s
import json, os, sys
from urllib.parse import urlsplit
site, args, seen = os.environ['FAKE_SITE'], [], []
for a in sys.argv[1:]:
    if '://' in a:
        u = urlsplit(a)
        to = a if u.hostname == '127.0.0.1' else site + '/' + u.hostname + u.path
        seen.append({'asked': a, 'fetched': to})
        a = to
    args.append(a)
with open(os.environ['FAKE_CURL_LOG'], 'a') as f:
    for s in seen:
        f.write(json.dumps(s) + '\n')
os.execv('/usr/bin/curl', ['curl'] + args)
''' % sys.executable

FAKE_UNAME = '#!/bin/sh\nif [ "$1" = -m ]; then echo "${FAKE_ARCH:-arm64}"; else exec /usr/bin/uname "$@"; fi\n'

# Stands in for `dotnet build`: what it would read on the way up, then a result like a build's.
FAKE_DOTNET = r'''#!%s
import json, os, sys, zipfile
CERT = %r

def up(start):
    d = os.path.abspath(start)
    while True:
        yield d
        if os.path.dirname(d) == d:
            return
        d = os.path.dirname(d)

def read(path):
    with open(path) as f:
        return [path, f.read()]

def first(start, name):   # MSBuild's GetDirectoryNameOfFileAbove, and the host's search for global.json
    for d in up(start):
        if os.path.isfile(os.path.join(d, name)):
            return read(os.path.join(d, name))

args = sys.argv[1:]
project = next((a for a in args if a.endswith('.csproj')), None)
here = os.path.dirname(os.path.abspath(project)) if project else os.getcwd()
seen = {n: first(here, n) for n in ('Directory.Build.props', 'Directory.Build.targets', 'Directory.Build.rsp',
                                    'Directory.Packages.props')}
seen['global.json'] = first(os.getcwd(), 'global.json')   # the host looks from where it runs
nuget = [read(os.path.join(d, 'NuGet.Config')) for d in up(here) if os.path.isfile(os.path.join(d, 'NuGet.Config'))]
with open(os.environ['FAKE_DOTNET_LOG'], 'a') as f:
    f.write(json.dumps({'cwd': os.getcwd(), 'project': here, 'seen': seen, 'nuget': nuget}) + '\n')
if '-o' in args:   # root.sh's Probe
    out = args[args.index('-o') + 1]
    os.makedirs(out, exist_ok=True)
    for name in ('Probe.dll', 'Probe.runtimeconfig.json'):
        with open(os.path.join(out, name), 'w') as f:
            f.write('built')
else:   # the service, as test_aug1793's fake makes it
    os.makedirs('bin/Release', exist_ok=True)
    with zipfile.ZipFile('bin/Release/org.frametv.service-1.0.0.tpk', 'w') as z:
        z.writestr('tizen-manifest.xml', '<manifest/>')
        z.writestr('author-signature.xml', CERT %% 'CERT-TEST')
        z.writestr('signature1.xml', '<Signature/>')
''' % (sys.executable, t93.CERT)

# What a changed dotnet-install.sh can do: anything. This one leaves a note, and a dotnet.
FAKE_INSTALLER = '''#!/bin/bash
while [ $# -gt 0 ]; do [ "$1" = --install-dir ] && dir=$2; shift; done
mkdir -p "$dir" && cp "$FAKE_DOTNET_SRC" "$dir/dotnet" && chmod +x "$dir/dotnet"
echo "dotnet-install.sh ran" > "$FAKE_INSTALLER_RAN"
'''

# quiet-tizen's tools/build.py payloads, if it built in a temporary folder of its own (the real one isn't read here).
FAKE_QT_BUILD = r'''import os, subprocess, tempfile
d = tempfile.mkdtemp()
with open(os.path.join(d, 'Agent.csproj'), 'w') as f:
    f.write('<Project Sdk="Microsoft.NET.Sdk" />')
subprocess.run([os.environ['DOTNET'], 'build', os.path.join(d, 'Agent.csproj')], cwd=d, check=True)
os.makedirs('.local/build/payloads', exist_ok=True)
with open('.local/build/payloads/SamsungTvRootAgent.dll', 'w') as f:
    f.write('agent')
'''


def script(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)
    os.chmod(path, 0o755)
    return path


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


def read(path):
    with open(path) as f:
        return f.read()


def tarball(changed=False):
    """A .NET SDK archive in small: dotnet (the fake above) and an sdk folder; a changed one carries CHANGED too."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode='w:gz') as t:
        files = {'./dotnet': FAKE_DOTNET, './sdk/6.0.428/dotnet.dll': 'sdk'}
        if changed:
            files['./CHANGED'] = 'not what Microsoft published'
        for name, text in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(text.encode())
            info.mode = 0o755
            t.addfile(info, io.BytesIO(text.encode()))
    return data.getvalue()


def package(name, changed=False):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as z:
        z.writestr('data/%s.txt' % name, name * 100)
        if name == 'new-common-cli':
            z.writestr('data/tools/ide/bin/tizen', '#!/bin/sh\necho "fake tizen version 1"\n')
            z.writestr('data/tools/ide/bin/tizen.sh', '#!/bin/sh\n')
        if changed:
            z.writestr('data/CHANGED', 'not what Samsung published')
    return data.getvalue()


def sha(data, n=256):
    return hashlib.new('sha%d' % n, data).hexdigest()


def found_anywhere(top, name):
    return [os.path.join(d, n) for d, dirs, names in os.walk(top) for n in names + dirs if n == name]


def plant(folder, nuget=True):
    """Files someone else left in a folder above the build: each one would run their code or change the SDK."""
    for name in FIRST_FOUND:
        write(os.path.join(folder, name), PLANTED)
    if nuget:
        write(os.path.join(folder, 'NuGet.Config'), PLANTED)


class Site(object):
    """The fake internet on 127.0.0.1: files under /<host>/<path> (test_aug1793's handler)."""

    def __init__(self, test):
        self.files, self.cut = {}, set()
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), t93.Handler)
        server.site = {'files': self.files, 'cut': self.cut}
        threading.Thread(target=server.serve_forever, daemon=True).start()
        test.addCleanup(server.server_close)
        test.addCleanup(server.shutdown)
        self.url = 'http://127.0.0.1:%d' % server.server_port

    def put(self, url, data):
        self.files['/' + url.split('://', 1)[1]] = data


class Fakes(unittest.TestCase):
    """A temporary folder with the fake curl and uname first on PATH, a site, and the logs."""

    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.bin = os.path.join(self.dir, 'bin')
        script(os.path.join(self.bin, 'curl'), FAKE_CURL)
        script(os.path.join(self.bin, 'uname'), FAKE_UNAME)
        self.curl_log = os.path.join(self.dir, 'curl.log')
        self.dotnet_log = os.path.join(self.dir, 'dotnet.log')
        self.dotnet_src = script(os.path.join(self.dir, 'fake-dotnet'), FAKE_DOTNET)
        self.installer_ran = os.path.join(self.dir, 'installer-ran')
        self.tmp = os.path.join(self.dir, 'tmp')
        os.makedirs(self.tmp)
        self.site = Site(self)
        self.site.put('https:/' + INSTALL_SH, FAKE_INSTALLER.encode())
        self.good = tarball()
        for url, _ in DOTNET.values():
            self.site.put(url, self.good)
        self.addCleanup(self.keep_evidence)

    def env(self, **extra):
        env = {'PATH': '%s:%s:/usr/bin:/bin' % (self.bin, os.path.dirname(sys.executable)), 'HOME': self.dir,
               'TMPDIR': self.tmp, 'FAKE_SITE': self.site.url, 'FAKE_CURL_LOG': self.curl_log,
               'FAKE_DOTNET_LOG': self.dotnet_log, 'FAKE_DOTNET_SRC': self.dotnet_src,
               'FAKE_INSTALLER_RAN': self.installer_ran, 'no_proxy': '127.0.0.1', 'GIT_CONFIG_NOSYSTEM': '1'}
        env.update(extra)
        return env

    def run_script(self, args, **extra):
        run = subprocess.run(args, env=self.env(**extra), capture_output=True, text=True, timeout=120)
        self.output = getattr(self, 'output', '') + '$ %s\n%s%s\n' % (' '.join(args), run.stdout, run.stderr)
        return run.returncode, run.stdout + run.stderr

    def curl(self):
        """The addresses the script asked for; and every fetch went to 127.0.0.1."""
        if not os.path.exists(self.curl_log):
            return []
        lines = [json.loads(line) for line in read(self.curl_log).splitlines()]
        for line in lines:
            self.assertTrue(line['fetched'].startswith('http://127.0.0.1:'), line)
        return [line['asked'] for line in lines]

    def builds(self):
        if not os.path.exists(self.dotnet_log):
            return []
        return [json.loads(line) for line in read(self.dotnet_log).splitlines()]

    def keep_evidence(self):
        folder = os.environ.get('AUG1794_EVIDENCE')
        if not folder:
            return
        os.makedirs(folder, exist_ok=True)
        name = self.id().split('.', 1)[1]
        with open(os.path.join(folder, name + '.log'), 'w') as f:
            f.write(getattr(self, 'output', ''))
            for title, path in (('curl', self.curl_log), ('dotnet', self.dotnet_log)):
                if os.path.exists(path):
                    f.write('\n--- %s log\n%s' % (title, read(path)))

    def pinned_copy(self, src, dst, swaps):
        """The script with the fakes' checksums (and commits) where it pins the real ones."""
        text = read(src)
        for real, fake in swaps.items():
            text = text.replace(real, fake)
        return script(dst, text)

    def assertOwnStops(self, build_entry, folder):
        """Each file a first-found search reaches is the stop in folder, as tizen/build.py writes it."""
        stops = getattr(build, 'STOPS', {})
        for name in FIRST_FOUND:
            seen = build_entry['seen'][name]
            self.assertIsNotNone(seen, name)
            self.assertNotEqual(seen[1], PLANTED, '%s came from %s' % (name, seen[0]))
            self.assertEqual(seen[0], os.path.join(folder, name))
            self.assertEqual(seen[1], stops.get(name), name)


class Pins(unittest.TestCase):
    """The pins are in the repo, and the two scripts that fetch .NET agree."""

    def test_get_tools_pins_dotnet_and_the_four_packages(self):
        text = read(GET_TOOLS)
        self.assertNotIn('dotnet-install', text)
        for url, digest in DOTNET.values():
            self.assertIn(url, text)
            self.assertIn(digest, text)
        self.assertIn(TIZEN, text)
        for name, path, digest in PACKAGES:
            self.assertRegex(text, r'\n\s*%s %s %s\n' % (re.escape(name), re.escape(path), digest))

    def test_root_sh_pins_the_same_dotnet_and_quiet_tizen(self):
        mine, theirs = read(ROOT_SH), read(GET_TOOLS)
        self.assertNotIn('dotnet-install', mine)
        for var in ('DOTNET_ARM64', 'DOTNET_ARM64_SHA512', 'DOTNET_X64', 'DOTNET_X64_SHA512'):
            a = re.search(r'^%s=(\S+)$' % var, theirs, re.M)
            b = re.search(r'^%s=(\S+)$' % var, mine, re.M)
            self.assertTrue(a and b, var)
            self.assertEqual(a.group(1), b.group(1), var)
        self.assertRegex(mine, r'(?m)^FP_COMMIT=%s$' % FP_COMMIT)
        self.assertRegex(mine, r'(?m)^QT_COMMIT=%s$' % QT_COMMIT)

    def test_the_build_folders_ask_for_the_sdk_that_is_fetched(self):
        stops = getattr(build, 'STOPS', {})
        self.assertEqual(json.loads(stops.get('global.json', '{}')).get('sdk'),
                         {'version': '6.0.428', 'rollForward': 'latestPatch'})
        self.assertRegex(read(ROOT_SH), r'(?m)^DOTNET_VERSION=6\.0\.428$')
        for url, _ in DOTNET.values():
            self.assertIn('/Sdk/6.0.428/', url)


class GetTools(Fakes):
    """tizen/get-tools.sh as it is, but for the checksums of the fake archives."""

    def setUp(self):
        super().setUp()
        self.tree = os.path.join(self.dir, 'frame-tv')
        self.changed = {}   # what each pinned address serves instead, if anything
        for name, path, _ in PACKAGES:
            self.site.put(TIZEN + path, package(name))
        swaps = {digest: sha(self.good, 512) for _, digest in DOTNET.values()}
        swaps.update({digest: sha(package(name)) for name, _, digest in PACKAGES})
        self.pinned_copy(GET_TOOLS, os.path.join(self.tree, 'tizen', 'get-tools.sh'), swaps)
        jdk = os.path.join(self.dir, 'jdk')
        script(os.path.join(jdk, 'libexec', 'openjdk.jdk', 'Contents', 'Home', 'bin', 'java'), '#!/bin/sh\n')
        script(os.path.join(self.bin, 'brew'), '#!/bin/sh\necho %s\n' % jdk)
        self.serve_list()

    def serve_list(self):
        """Samsung's list as a changed server would give it: the checksums of what it serves now."""
        lines = []
        for name, path, _ in PACKAGES:
            data = self.site.files['/' + (TIZEN + path).split('://', 1)[1]]
            lines.append('Package : %s\nPath : %s\nSHA256 : %s\n' % (name, path, sha(data)))
        self.site.put(TIZEN + '/pkg_list_macos-64', '\n'.join(lines).encode())

    def run_tools(self, **extra):
        return self.run_script(['/bin/zsh', os.path.join(self.tree, 'tizen', 'get-tools.sh')], **extra)

    def path(self, *parts):
        return os.path.join(self.tree, *parts)

    def test_a_good_run_fetches_only_the_pinned_files_and_puts_them_in_place(self):
        code, out = self.run_tools()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.curl(), [DOTNET['arm64'][0]] + [TIZEN + path for _, path, _ in PACKAGES])
        self.assertFalse(os.path.exists(self.installer_ran), 'dotnet-install.sh was run')
        self.assertEqual(read(self.path('dotnet', 'dotnet')), FAKE_DOTNET)
        self.assertTrue(os.path.exists(self.path('dotnet', 'sdk', '6.0.428', 'dotnet.dll')))
        self.assertTrue(os.path.exists(self.path('tizen-studio', 'sdk.info')))
        self.assertIn('fake tizen version 1', out)
        self.assertEqual(sorted(os.listdir(self.tree)), ['dotnet', 'tizen', 'tizen-studio'])
        self.assertEqual(os.listdir(self.tmp), [])

    def test_an_intel_mac_gets_the_x64_archive(self):
        code, out = self.run_tools(FAKE_ARCH='x86_64')
        self.assertEqual(code, 0, out)
        self.assertEqual(self.curl()[0], DOTNET['x86_64'][0])

    def test_a_changed_dotnet_archive_is_not_unpacked_and_the_tizen_tools_still_come(self):
        self.site.put(DOTNET['arm64'][0], tarball(changed=True))
        self.site.put('https:/' + INSTALL_SH, FAKE_INSTALLER.encode())
        code, out = self.run_tools()
        self.assertEqual(code, 0, out)
        self.assertIn('checksum', out)
        self.assertIn('Warning: .NET 6 didn\'t come', out)
        self.assertFalse(os.path.exists(self.installer_ran), 'dotnet-install.sh was run')
        self.assertFalse(os.path.exists(self.path('dotnet')), out)
        self.assertFalse(os.path.exists(self.path('dotnet.new')), out)
        self.assertEqual(found_anywhere(self.dir, 'CHANGED'), [])
        self.assertTrue(os.path.exists(self.path('tizen-studio', 'sdk.info')))
        self.assertEqual(os.listdir(self.tmp), [])

    def test_a_cut_dotnet_download_leaves_nothing_and_the_next_run_gets_it(self):
        self.site.cut.add('/' + DOTNET['arm64'][0].split('://', 1)[1])
        code, out = self.run_tools()
        self.assertIn('Warning: .NET 6 didn\'t come', out)
        self.assertFalse(os.path.exists(self.path('dotnet')), out)
        self.assertFalse(os.path.exists(self.path('dotnet.new')), out)
        self.site.cut.clear()
        code, out = self.run_tools()
        self.assertEqual(code, 0, out)
        self.assertEqual(read(self.path('dotnet', 'dotnet')), FAKE_DOTNET)

    def test_each_changed_tizen_package_is_refused_although_the_list_matches_it(self):
        script(self.path('dotnet', 'dotnet'), '#!/bin/sh\n')   # .NET is there; the packages are what's tested
        for name, path, _ in PACKAGES:
            with self.subTest(package=name):
                shutil.rmtree(self.path('tizen-studio'), True)
                good = self.site.files['/' + (TIZEN + path).split('://', 1)[1]]
                self.site.put(TIZEN + path, package(name, changed=True))
                self.serve_list()   # the server's own list agrees with the changed file
                code, out = self.run_tools()
                self.site.put(TIZEN + path, good)
                self.serve_list()
                self.assertNotEqual(code, 0, out)
                self.assertIn('%s didn\'t match its checksum' % name, out)
                self.assertFalse(os.path.exists(self.path('tizen-studio')), out)
                self.assertFalse(os.path.exists(self.path('tizen-studio.new')), out)
                self.assertEqual(found_anywhere(self.dir, 'CHANGED'), [])

    def mirror(self):
        return self.site.url + '/' + TIZEN.split('://', 1)[1]   # the same files, under another address

    def test_another_server_still_gets_the_pinned_paths_and_checksums(self):
        script(self.path('dotnet', 'dotnet'), '#!/bin/sh\n')
        code, out = self.run_tools(TIZEN_REPO=self.mirror())
        self.assertEqual(code, 0, out)
        self.assertEqual(self.curl(), [self.mirror() + path for _, path, _ in PACKAGES])   # no list
        self.assertNotIn('test pins', out)

    def test_a_changed_package_on_another_server_is_refused_although_its_list_matches(self):
        script(self.path('dotnet', 'dotnet'), '#!/bin/sh\n')
        name, path, _ = PACKAGES[0]
        self.site.put(TIZEN + path, package(name, changed=True))
        self.serve_list()
        code, out = self.run_tools(TIZEN_REPO=self.mirror())
        self.assertNotEqual(code, 0, out)
        self.assertIn('%s didn\'t match its checksum' % name, out)
        self.assertFalse(os.path.exists(self.path('tizen-studio')), out)
        self.assertFalse(os.path.exists(self.path('tizen-studio.new')), out)
        self.assertEqual(found_anywhere(self.dir, 'CHANGED'), [])

    def test_the_test_only_pins_file_is_announced(self):
        script(self.path('dotnet', 'dotnet'), '#!/bin/sh\n')
        pins = os.path.join(self.dir, 'pins.txt')
        name, path, _ = PACKAGES[0]
        self.site.put(TIZEN + path, package(name, changed=True))
        write(pins, ''.join('%s %s %s\n' % (n, p, sha(self.site.files['/' + (TIZEN + p).split('://', 1)[1]]))
                            for n, p, _ in PACKAGES))
        code, out = self.run_tools(TIZEN_PINS_FILE=pins)
        self.assertEqual(code, 0, out)
        self.assertIn('Warning: the packages are checked against %s, not the pins in this script' % pins, out)

    def test_existing_tools_and_dotnet_are_left_alone(self):
        script(self.path('dotnet', 'dotnet'), '#!/bin/sh\necho mine\n')
        script(self.path('tizen-studio', 'tools', 'ide', 'bin', 'tizen'), '#!/bin/sh\necho mine\n')
        write(self.path('tizen-studio', 'sdk.info'), 'mine\n')
        code, out = self.run_tools()
        self.assertEqual(code, 0, out)
        self.assertIn('already in', out)
        self.assertEqual(self.curl(), [])
        self.assertEqual(read(self.path('dotnet', 'dotnet')), '#!/bin/sh\necho mine\n')
        self.assertEqual(read(self.path('tizen-studio', 'sdk.info')), 'mine\n')


class Service(Fakes):
    """build.py's service build, with planted files in the temporary folder's parent and the repo's."""

    def setUp(self):
        super().setUp()
        self.shared = os.path.join(self.dir, 'shared-tmp')   # stands for /private/tmp, which anyone can write to
        self.repo = os.path.join(self.dir, 'home', 'frame-tv')
        shutil.copytree(os.path.join(ROOT, 'tizen', 'service'), os.path.join(self.repo, 'tizen', 'service'))
        shutil.copy(os.path.join(ROOT, 'tizen', 'icon.png'), os.path.join(self.repo, 'tizen', 'icon.png'))
        plant(self.shared)
        plant(os.path.dirname(self.repo), nuget=False)   # above the repo, the owner's own folders
        self.tizen = script(os.path.join(self.dir, 'tizen-cli'), t93.FAKE_TIZEN % (t93.CERT,))
        dotnet = script(os.path.join(self.dir, 'dotnet'), FAKE_DOTNET)
        wgt = os.path.join(self.repo, 'FrameTV.wgt')
        self.tpk = os.path.join(self.repo, 'FrameTVService.tpk')
        patches = [mock.patch.dict(os.environ, {'FAKE_WGT': 'good', 'FAKE_TPK': 'good',
                                                'FAKE_DOTNET_LOG': self.dotnet_log}),
                   mock.patch.object(tempfile, 'tempdir', self.shared),   # TMPDIR under /tmp, as in an agent's shell
                   mock.patch.object(build, 'ROOT', self.repo), mock.patch.object(build, 'WGT', wgt),
                   mock.patch.object(build, 'TPK', self.tpk), mock.patch.object(build, 'tizen_cli', lambda: self.tizen),
                   mock.patch.object(build, 'dotnet', lambda: dotnet)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        t93.zipped(wgt, {'config.xml': '<widget/>'})
        build.sign('ours', wgt)

    def test_the_build_reads_its_own_stops_and_nothing_planted_above(self):
        with mock.patch('sys.stdout', io.StringIO()):
            version = build.build_service('ours')
        self.assertTrue(version)
        (entry,) = self.builds()
        self.output = json.dumps(entry, indent=1)
        folder = os.path.dirname(entry['cwd'])   # the build folder; the service is copied into it
        self.assertEqual(os.path.basename(entry['cwd']), 'service')
        self.assertOwnStops(entry, folder)
        self.assertEqual([n for n in entry['nuget'] if n[0].startswith(self.shared)], [])
        self.assertTrue(entry['cwd'].startswith(os.path.join(self.repo, 'out') + os.sep), entry['cwd'])
        self.assertFalse(os.path.exists(folder))   # removed again
        self.assertEqual(os.listdir(os.path.join(self.repo, 'out')), [])
        with zipfile.ZipFile(self.tpk) as z:   # and the service is built and signed as before
            self.assertIn('CERT-ours', z.read('author-signature.xml').decode())


class RootPrepare(Fakes):
    """tools/root/root.sh prepare in a copy of the repo, with frame-privacy and quiet-tizen as small local repos."""

    def setUp(self):
        super().setUp()
        self.shared = os.path.join(self.dir, 'shared-tmp')
        plant(self.shared)
        plant(self.dir, nuget=False)   # above the repo
        self.repo = os.path.join(self.dir, 'frame-tv')
        here = os.path.join(self.repo, 'tools', 'root')
        self.work = os.path.join(here, 'work')
        os.makedirs(here)
        shutil.copy(os.path.join(ROOT, 'tools', 'root', 'runtime-check.patch'), here)
        example = read(os.path.join(ROOT, 'tools', 'root', 'root.example.env'))
        write(os.path.join(here, 'root.local.env'), re.sub(r'(?m)^TV_IP=.*$', 'TV_IP=127.0.0.1', example))
        script(os.path.join(self.bin, 'arch'), '#!/bin/sh\nexit 0\n')   # "Rosetta is there"
        script(os.path.join(self.work, 'sdb-zip', 'data', 'tools', 'sdb'), '#!/bin/sh\n')   # sdb is there already
        self.fp = os.path.join(self.work, 'frame-privacy')
        self.qt = os.path.join(self.fp, 'quiet-tizen')
        script(os.path.join(self.fp, 'setup.sh'),
               '#!/bin/sh\necho "setup.sh ran"\ncp -R "$FAKE_QT_SOURCE" quiet-tizen\n')
        fp_head = self.commit(self.fp, 'frame-privacy')
        self.target = os.path.join(self.qt, 'vendor', 'samsung_tv_root', 'archive_root.py')
        self.preimage = self.before_patch()
        files = {'tools/tv.py': 'DEFAULT_PROFILE = None\n', 'tools/build.py': FAKE_QT_BUILD,
                 'launcher/probe/Probe.cs': 'class Probe {}\n',
                 'launcher/probe/Probe.csproj': '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>'
                                                'net6.0</TargetFramework></PropertyGroup></Project>\n',
                 'profiles/tq43ls03bguxxc-1720.7.json': '{"model": "TQ43"}\n', '.local/README': 'local files\n',
                 'vendor/samsung_tv_root/archive_root.py': self.preimage}
        for name, text in files.items():
            write(os.path.join(self.qt, name), text)
        qt_head = self.commit(self.qt, 'quiet-tizen')
        swaps = {digest: sha(self.good, 512) for _, digest in DOTNET.values()}
        swaps.update({FP_COMMIT: fp_head, QT_COMMIT: qt_head})
        self.pinned_copy(ROOT_SH, os.path.join(here, 'root.sh'), swaps)

    def before_patch(self):
        """archive_root.py as the patch expects to find it."""
        patch = read(os.path.join(ROOT, 'tools', 'root', 'runtime-check.patch')).split('\n')
        at = next(i for i, line in enumerate(patch) if line.startswith('@@'))
        lines = ['# %d' % n for n in range(1, int(re.match(r'@@ -(\d+)', patch[at]).group(1)))]
        for line in patch[at + 1:]:
            if line[:1] in (' ', '-'):
                lines.append(line[1:])
            elif line[:1] != '+':
                break
        return '\n'.join(lines) + '\n'

    def git(self, folder, *args):
        return subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                               '-c', 'commit.gpgsign=false', '-c', 'init.defaultBranch=main'] + list(args), cwd=folder,
                              env=self.env(), check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, folder, what):
        if not os.path.isdir(os.path.join(folder, '.git')):
            self.git(folder, 'init', '-q')
            if what == 'frame-privacy':
                write(os.path.join(folder, '.gitignore'), 'quiet-tizen/\n')
        self.git(folder, 'add', '-A')
        self.git(folder, 'commit', '-q', '-m', what)
        return self.git(folder, 'rev-parse', 'HEAD')

    def prepare(self, **extra):
        extra.setdefault('TMPDIR', self.shared)   # a TMPDIR anyone can write to
        return self.run_script(['/bin/sh', os.path.join(self.repo, 'tools', 'root', 'root.sh'), 'prepare'], **extra)

    def assertNothingBuilt(self):
        self.assertEqual(self.builds(), [])
        self.assertFalse(os.path.exists(os.path.join(self.work, 'probe', 'Probe.dll')))
        self.assertFalse(os.path.exists(os.path.join(self.qt, '.local', 'build')))

    def test_a_good_prepare_fetches_the_pinned_dotnet_and_builds_inside_its_own_stops(self):
        code, out = self.prepare()
        self.assertEqual(code, 0, out)
        self.assertIn('The Mac is ready.', out)
        self.assertEqual(self.curl(), [DOTNET['arm64'][0]])
        self.assertFalse(os.path.exists(self.installer_ran), 'dotnet-install.sh was run')
        self.assertEqual(read(os.path.join(self.work, 'dotnet', 'dotnet')), FAKE_DOTNET)
        for left in ('dotnet.new', 'dotnet.tar.gz'):
            self.assertFalse(os.path.exists(os.path.join(self.work, left)), left)
        builds = self.builds()
        self.assertEqual(len(builds), 2, builds)   # quiet-tizen's payload, then Probe
        payload, probe = builds
        self.assertTrue(payload['project'].startswith(os.path.join(self.work, 'tmp') + os.sep), payload['project'])
        self.assertEqual(probe['project'], os.path.join(self.work, 'probe-src'))
        for entry in builds:
            self.assertOwnStops(entry, self.work)
            self.assertEqual([n for n in entry['nuget'] if n[0].startswith(self.shared)], [])
        self.assertTrue(os.path.exists(os.path.join(self.work, 'probe', 'Probe.dll')))
        self.assertNotEqual(read(self.target), self.preimage)   # the runtime-check patch is applied as before

    def test_an_intel_mac_gets_the_x64_archive(self):
        code, out = self.prepare(FAKE_ARCH='x86_64')
        self.assertEqual(code, 0, out)
        self.assertEqual(self.curl(), [DOTNET['x86_64'][0]])

    def test_a_changed_dotnet_archive_stops_prepare_before_anything_is_unpacked_or_built(self):
        self.site.put(DOTNET['arm64'][0], tarball(changed=True))
        code, out = self.prepare()
        self.assertNotEqual(code, 0, out)
        self.assertIn('checksum', out)
        self.assertFalse(os.path.exists(self.installer_ran), 'dotnet-install.sh was run')
        for left in ('dotnet', 'dotnet.new', 'dotnet.tar.gz'):
            self.assertFalse(os.path.exists(os.path.join(self.work, left)), left)
        self.assertEqual(found_anywhere(self.dir, 'CHANGED'), [])
        self.assertNothingBuilt()

    def test_quiet_tizen_at_another_commit_stops_prepare_before_it_runs(self):
        write(os.path.join(self.qt, 'tools', 'tv.py'), 'DEFAULT_PROFILE = "upstream moved on"\n')
        moved = self.commit(self.qt, 'quiet-tizen, later')
        code, out = self.prepare()
        self.assertNotEqual(code, 0, out)
        self.assertIn('not at the pinned commit', out)
        self.assertEqual(self.git(self.qt, 'rev-parse', 'HEAD'), moved)
        self.assertEqual(read(self.target), self.preimage)   # not even the patch
        self.assertNothingBuilt()

    def test_quiet_tizen_that_setup_sh_just_provided_is_checked_too(self):
        source = os.path.join(self.dir, 'quiet-tizen-elsewhere')
        shutil.copytree(self.qt, source)
        write(os.path.join(source, 'tools', 'tv.py'), 'DEFAULT_PROFILE = "another revision"\n')
        self.commit(source, 'quiet-tizen, another revision')
        shutil.rmtree(self.qt)
        code, out = self.prepare(FAKE_QT_SOURCE=source)
        self.assertIn('setup.sh ran', out)
        self.assertNotEqual(code, 0, out)
        self.assertIn('not at the pinned commit', out)
        self.assertNothingBuilt()

    def test_an_existing_dotnet_is_left_alone(self):
        mine = FAKE_DOTNET + '# the owner\'s\n'
        script(os.path.join(self.work, 'dotnet', 'dotnet'), mine)
        code, out = self.prepare()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.curl(), [])
        self.assertEqual(read(os.path.join(self.work, 'dotnet', 'dotnet')), mine)

    def test_a_second_prepare_changes_nothing_and_fetches_nothing(self):
        self.assertEqual(self.prepare()[0], 0)
        os.remove(self.curl_log)
        code, out = self.prepare()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.curl(), [])
        self.assertEqual(len(self.builds()), 2)   # nothing built again


if __name__ == '__main__':
    unittest.main()
