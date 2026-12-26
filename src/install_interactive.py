import runtime_manager as m
import re, sys
print('Review runtime/integration/dependency-lock.json first. Installing will execute third-party Python imports in a separate environment.')
key=input('Enter reviewed lock SHA-256, or press Enter to cancel: ').strip()
if not key: sys.exit(0)
if not re.fullmatch('[0-9a-f]{64}',key): sys.exit(2)
rc=m.main(['install','--approve-lock',key])
if rc: sys.exit(rc)
if input('Select this environment for integration only? Type SELECT: ').strip()=='SELECT':
    sys.exit(m.main(['select',key]))
