#!/usr/bin/env python3
"""Builds Frame TV for Samsung TVs (Tizen): FrameTV.wgt, the app package the TV installs.

    python3 tizen/build.py                 # → FrameTV.wgt, not signed yet
    python3 tizen/build.py --sign PROFILE  # signed with a certificate profile of Samsung's Tizen tools
    python3 tizen/build.py --preview       # also leaves the files in out/tizen/ to open index.html in a browser,
                                           # with sample data in place of the tokens (--preview-tokens: the real ones)
    python3 tizen/build.py --config other.properties
    python3 tizen/build.py --generic       # without config.properties: the TV's time zone picks the city (the check)
    python3 tizen/build.py --setup URL     # "Upload config" on the TV sends to URL (tools/setup.py), sealed with a
                                           # new setup_key, saved in the config: an app built before can't upload.
                                           # Without --setup the config's setup_key is cleared: no app can upload

The home screen (web/) with tizen/config.xml and tizen/icon.png, in a zip as Tizen Studio makes it. TVs only install
signed packages: --sign uses `tizen package` from tizen-studio/ (or Tizen Studio elsewhere) with a profile made there.
With --sign it also builds FrameTVService.tpk (tizen/service/, the TV's own settings for Frame Art's TV tab) when .NET 6
is there (tizen/get-tools.sh); without it Frame TV works as before, only the TV tab has less.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from xml.etree import ElementTree

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import webapp  # noqa: E402

OUT = os.path.join(ROOT, 'out', 'tizen')
WGT = os.path.join(ROOT, 'FrameTV.wgt')
TPK = os.path.join(ROOT, 'FrameTVService.tpk')
# dotnet, MSBuild and NuGet look for these in every folder above a build and take the first they find; the service's
# build folder has its own, so nothing above it is read. The SDK is the one tizen/get-tools.sh fetches (AUG-1794).
STOPS = {'Directory.Build.props': '<Project />\n', 'Directory.Build.targets': '<Project />\n',
         'Directory.Build.rsp': '', 'Directory.Packages.props': '<Project />\n',
         'global.json': '{"sdk": {"version": "6.0.428", "rollForward": "latestPatch"}}\n'}


def tizen_cli():
    """Samsung's `tizen` command (Tizen Studio or the Tizen SDK), or None."""
    name = 'tizen.bat' if os.name == 'nt' else 'tizen'
    home = os.path.expanduser('~')
    for base in (os.environ.get('TIZEN_STUDIO', ''), os.path.join(ROOT, 'tizen-studio'),
                 os.path.join(home, 'tizen-studio'), os.path.join(home, 'tizen-sdk'), 'C:\\tizen-studio'):
        path = os.path.join(base, 'tools', 'ide', 'bin', name)
        if base and os.path.exists(path):
            return path
    return shutil.which('tizen')


def author_certs(package):
    """The certificates in a package's author-signature.xml (their text, in order); empty when it has none."""
    try:
        with zipfile.ZipFile(package) as z:
            root = ElementTree.fromstring(z.read('author-signature.xml'))
    except (OSError, KeyError, zipfile.BadZipFile, ElementTree.ParseError):
        return []
    return [''.join(e.text.split()) for e in root.iter() if e.tag.endswith('}X509Certificate') and e.text]


def sign(profile, package, like=None, dest=None):
    """Signs package with the profile, in a temporary folder; the result goes to dest (package itself when not given)
    only when it carries both signatures and, with like, the same author certificate as that package. Tizen's own
    tools exit 0 without re-signing when they can't, and the service comes out of dotnet signed with Samsung's public
    test key, so having signatures isn't proof the profile was used (AUG-1793)."""
    cli = tizen_cli()
    if not cli:
        sys.exit('Signing needs Samsung\'s Tizen tools (tizen-studio/ in this folder, or Tizen Studio). Not found: set '
                 'TIZEN_STUDIO to where they are installed.')
    kind = package.rsplit('.', 1)[1]
    out = tempfile.mkdtemp()
    try:
        run = subprocess.run([cli, 'package', '-t', kind, '-s', profile, '-o', out, '--', package],
                             capture_output=True, text=True)
        made = [n for n in os.listdir(out) if n.endswith('.' + kind)]
        if run.returncode != 0 or not made:
            sys.exit('`tizen package` didn\'t sign it:\n' + (run.stdout + run.stderr).strip())
        signed = os.path.join(out, made[0])
        with zipfile.ZipFile(signed) as z:
            names = z.namelist()
        if 'author-signature.xml' not in names or 'signature1.xml' not in names:
            sys.exit('The package came back without its signatures.')
        if like is not None:
            mine = author_certs(like)
            if not mine or author_certs(signed) != mine:
                sys.exit('%s wasn\'t signed with the certificate of %s: `tizen package` kept another one. Nothing '
                         'was put in place.' % (os.path.basename(package), os.path.basename(like)))
        os.chmod(signed, 0o600)   # Frame TV's holds the tokens
        shutil.move(signed, dest or package)
    finally:
        shutil.rmtree(out, ignore_errors=True)


def dotnet():
    """The .NET 6 SDK's dotnet (tizen/get-tools.sh puts it in dotnet/), or None."""
    for path in (os.environ.get('DOTNET', ''), os.path.join(ROOT, 'dotnet', 'dotnet'),
                 os.path.join(ROOT, 'tools', 'root', 'work', 'dotnet', 'dotnet')):
        if path and os.path.exists(path):
            return path
    return shutil.which('dotnet')


def build_service(profile):
    """FrameTVService.tpk, signed like Frame TV; None when there's no .NET to build it with."""
    if os.path.exists(TPK):   # an older one must not stay when this build can't make a new one
        os.remove(TPK)
    cli = dotnet()
    if not cli:
        return None
    # In the repo's out/, not the temporary folder: NuGet reads every NuGet.Config above the build, and /tmp is
    # anyone's.
    os.makedirs(os.path.join(ROOT, 'out'), exist_ok=True)
    work = tempfile.mkdtemp(dir=os.path.join(ROOT, 'out'))
    try:
        for name, text in STOPS.items():
            with open(os.path.join(work, name), 'w', encoding='utf-8') as f:
                f.write(text)
        src = os.path.join(work, 'service')
        shutil.copytree(os.path.join(ROOT, 'tizen', 'service'), src)
        os.makedirs(os.path.join(src, 'shared', 'res'))
        shutil.copy(os.path.join(ROOT, 'tizen', 'icon.png'), os.path.join(src, 'shared', 'res', 'icon.png'))
        env = dict(os.environ, DOTNET_ROOT=os.path.dirname(os.path.realpath(cli)), DOTNET_CLI_TELEMETRY_OPTOUT='1',
                   DOTNET_NOLOGO='1')
        run = subprocess.run([cli, 'build', '-c', 'Release'], cwd=src, env=env, capture_output=True, text=True)
        made = [os.path.join(d, n) for d, _, names in os.walk(os.path.join(src, 'bin')) for n in names
                if n.endswith('.tpk')] if run.returncode == 0 else []
        if not made:
            sys.exit('`dotnet build` didn\'t build the service:\n' + (run.stdout + run.stderr).strip()[-3000:])
        sign(profile, made[0], like=WGT, dest=TPK)   # in place only once it's ours
    finally:
        shutil.rmtree(work, ignore_errors=True)
    with open(os.path.join(ROOT, 'tizen', 'service', 'tizen-manifest.xml'), encoding='utf-8') as f:
        version = re.search(r'<manifest [^>]*?\sversion="([^"]+)"', f.read()).group(1)
    return version


def build(preview, config, profile, tokens=False):
    with open(os.path.join(ROOT, 'tizen', 'config.xml'), encoding='utf-8') as f:
        manifest = f.read()
    app_id = re.search(r'<tizen:application id="([^"]+)"', manifest).group(1)
    version = re.search(r'<widget [^>]*version="([^"]+)"', manifest).group(1)
    app = webapp.files(config, 'tizen/build.py')
    for name in ('config.xml', 'icon.png'):
        with open(os.path.join(ROOT, 'tizen', name), 'rb') as f:
            app[name] = f.read()

    with webapp.open_private(WGT) as f, zipfile.ZipFile(f, 'w', zipfile.ZIP_DEFLATED) as z:
        for path in sorted(app):
            z.writestr(path, app[path])
    if profile:
        sign(profile, WGT)

    if preview:
        shown = dict(app)
        if not tokens:
            shown['config.js'] = webapp.config_js(webapp.without_secrets(config), 'tizen/build.py')
        webapp.preview(shown, OUT)
        print('Preview: open out/tizen/index.html in a browser, as a file (%s).' %
              ('with your tokens: don\'t serve the folder' if tokens else 'sample data in place of the tokens'))
    print('Built %s (%s %s, %d KB, %s)' % (os.path.basename(WGT), app_id, version, os.path.getsize(WGT) // 1024,
                                           'signed with "%s"' % profile if profile else 'not signed'))
    if profile:
        service = build_service(profile)
        print('Built %s (%s, %d KB)' % (os.path.basename(TPK), service, os.path.getsize(TPK) // 1024) if service else
              'No .NET 6 (tizen/get-tools.sh), so no FrameTVService.tpk: the TV tab shows less.')


def main(args):
    profile = args[args.index('--sign') + 1] if '--sign' in args else None
    config = webapp.config_from_args(args)
    if '--setup' in args:   # a new setup_key every time: an app built before can't upload any more (AUG-1786)
        if '--generic' in args:
            sys.exit('--setup needs a config file to keep setup_key in, not --generic.')
        try:
            config['setupKey'] = webapp.new_setup_key(webapp.config_path(args))
        except (OSError, ValueError) as e:
            sys.exit('Could not save a new setup_key: %s' % e)
        config['setupUrl'] = args[args.index('--setup') + 1]
    else:
        config.pop('setupKey', None)
        path = webapp.config_path(args)
        if '--generic' not in args and webapp.read_values(path).get('setup_key'):
            try:   # this package can't upload, and neither may the one before it (AUG-1786)
                webapp.write_values(path, {'setup_key': ''})
            except (OSError, ValueError) as e:
                sys.exit('Could not clear setup_key: %s' % e)
    build('--preview' in args or '--preview-tokens' in args, config, profile, '--preview-tokens' in args)


if __name__ == '__main__':
    main(sys.argv[1:])
