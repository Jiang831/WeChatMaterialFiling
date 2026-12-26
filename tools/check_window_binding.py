"""Read-only WMF compatibility check for wechatauto-replica PR 37.

https://github.com/fanyuantaier/wechatauto-replica/pull/37
No upstream code copied. No chat reads, window activation or message actions.
"""
from importlib.metadata import version
import json
import sys


def check(driver):
    windows = driver()._wechat_hwnds()
    if len(set(windows)) < 2:
        return 'NEED_TWO_WINDOWS', len(windows)
    processes = set()
    for handle in windows:
        bound = driver(hwnd=handle)
        pid = bound._pid_from_hwnd(handle)
        if not pid or bound._candidate_hwnds() != [handle]:
            return 'BINDING_FAILED', len(windows)
        processes.add(pid)
        # Simulate stale ownership on the local driver only.
        bound._bound_pid = -1
        if bound._candidate_hwnds() != []:
            return 'STALE_BINDING_ACCEPTED', len(windows)
    if len(processes) < 2:
        return 'NEED_TWO_PROCESSES', len(windows)
    return 'PASS', len(windows)


if __name__ == '__main__':
    try:
        from wechatauto.uia_driver import WeChatUIA
        package = version('wechatauto-replica')
        status, count = check(WeChatUIA)
        print(json.dumps(dict(version=package, status=status, windows=count)))
        sys.exit(0 if status == 'PASS' else 1)
    except Exception as exc:
        print(json.dumps(dict(status='BLOCKED', error=type(exc).__name__)))
        sys.exit(2)
