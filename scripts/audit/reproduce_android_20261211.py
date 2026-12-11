#!/usr/bin/env python3
"""Run audited Android classes on the host JVM with local fixtures and temporary files.

Usage: backend/.venv/bin/python scripts/audit/reproduce_android_20261211.py
This compiles current Main Kotlin via the repository toolchain, then invokes the
actual ChatRepository/ChatStateMachine/storage implementations, using org.json's
JVM dependency and Android API stubs. It does not launch an Android device.
"""
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def run(*args, **kwargs):
    result = subprocess.run(args, cwd=ROOT, text=True, capture_output=True, timeout=kwargs.pop('timeout', 180), **kwargs)
    if result.returncode:
        raise RuntimeError((result.stdout + result.stderr)[-5000:])
    return result.stdout


def main():
    run('bash', 'scripts/android/build.sh', '--offline', ':app:compileDebugKotlin')
    java = ROOT / '.android-build/jdk17/Contents/Home/bin'
    jsonjar = next((ROOT / '.android-build/gradle-home/caches/modules-2/files-2.1/org.json/json').glob('*/*/*.jar'))
    classpath = ':'.join(map(str, [ROOT / 'android/app/build/tmp/kotlin-classes/debug', jsonjar,
                                  ROOT / '.android-build/gradle-8.11.1/lib/kotlin-stdlib-2.0.20.jar',
                                  ROOT / '.android-build/sdk/platforms/android-35/android.jar']))
    result = {'head': run('git', 'rev-parse', 'HEAD').strip(), 'environment': 'host JVM; no emulator or real model',
              'reproductions': {}}
    with tempfile.TemporaryDirectory(prefix='orfa-jvm-audit-') as temporary:
        for name in ('AndroidStreamAudit', 'AndroidStorageAudit'):
            run(str(java / 'javac'), '-cp', classpath, '-d', temporary, str(ROOT / 'scripts/audit' / (name + '.java')))
            result['reproductions'][name] = json.loads(run(str(java / 'java'), '-cp', temporary + ':' + classpath, name, timeout=30))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
