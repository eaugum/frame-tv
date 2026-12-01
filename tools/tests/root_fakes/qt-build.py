"""Fake quiet-tizen tools/build.py for roottv's FakeRootSh: `payloads ...` writes .local/build/payloads/
SamsungTvRootAgent.dll and logs the call as qt-build in the fakes' call log. Nothing is fetched or compiled."""
import os
import sys

if sys.argv[1:2] != ['payloads']:
    sys.exit('fake build.py: only payloads is modelled')
with open(os.path.join(os.environ['FAKE_STATE'], 'calls.log'), 'a') as f:
    f.write('\t'.join(['qt-build'] + sys.argv[1:]) + '\n')
os.makedirs('.local/build/payloads', exist_ok=True)
with open('.local/build/payloads/SamsungTvRootAgent.dll', 'w') as f:
    f.write('fake payload\n')
