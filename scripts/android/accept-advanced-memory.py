"""Run focused native memory checks and archive screenshots through acceptance.sh."""
from datetime import datetime
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import time
from zoneinfo import ZoneInfo
import yaml

ROOT = Path(__file__).resolve().parents[2]
ACCEPTANCE = ROOT / 'acceptance'


def save_indices(entries):
    ids = {entry['acc_id'] for entry in entries}
    for path in (ACCEPTANCE / 'index.yaml', ACCEPTANCE / '_failed/index.yaml'):
        rows = yaml.safe_load(path.read_text()) if path.exists() else []
        if rows is not None and not isinstance(rows, list):
            raise ValueError('验收索引格式无效')
        kept = [r for r in (rows or []) if r.get('acc_id') not in ids]
        if path.parent.name == '_failed':
            current = {r['acc_id']: r for r in entries}
            for old in rows or []:
                if old.get('acc_id') in ids and old.get('run_manifest') != current[old['acc_id']].get('run_manifest'):
                    historical = dict(old)
                    historical['source_acc_id'] = old['acc_id']
                    historical['acc_id'] += '-' + Path(old.get('run_manifest', 'unknown')).parent.name
                    if not any(r['acc_id'] == historical['acc_id'] for r in kept):
                        kept.append(historical)
        kept += [r for r in entries if path.parent.name != '_failed' or r['status'] != 'passed']
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(kept, allow_unicode=True, sort_keys=False))


if len(sys.argv) == 3 and sys.argv[1] == '--review-run':
    run = (ROOT / sys.argv[2]).resolve()
    if not run.is_relative_to(ACCEPTANCE / 'runs'):
        raise ValueError('验收记录路径无效')
    manifest = yaml.safe_load((run / 'manifest.yaml').read_text())
    review = yaml.safe_load((run / 'visual-review.yaml').read_text())
    if manifest['tests']['failed'] or manifest['tests']['passed'] != 2 or not all(review['checks'].values()):
        raise ValueError('交互检查或视觉评审未通过')
    for entry in manifest['entries']:
        image = ROOT / entry['impl_ref']
        if sha256(image.read_bytes()).hexdigest() != review['image_sha256'][entry['acc_id']]:
            raise ValueError('评审截图版本不一致')
        entry['status'] = 'passed'
        entry['visual_review'] = str((run / 'visual-review.yaml').relative_to(ROOT))
    manifest['status'] = 'passed'
    (run / 'manifest.yaml').write_text(yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False))
    save_indices(manifest['entries'])
    print(str((run / 'manifest.yaml').relative_to(ROOT)))
    raise SystemExit(0)

started = time.time_ns()
now = datetime.now(ZoneInfo('Asia/Tokyo'))
run = ACCEPTANCE / 'runs' / ('advanced-memory-' + now.strftime('%Y%m%d-%H%M%S'))
run.mkdir(parents=True)
with (run / 'gradle.log').open('w') as log:
    result = subprocess.run(['bash', 'scripts/android/build.sh', *(['--offline'] if '--offline' in sys.argv[1:] else []), ':app:connectedDebugAndroidTest',
                             '-Pandroid.testInstrumentationRunnerArguments.class=org.openrailfanai.app.AdvancedMemoryInteractionTest'],
                            cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
spec = importlib.util.spec_from_file_location('native_memory_acceptance', ROOT / 'scripts/android/run-native-acceptance.py')
helper = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = helper
spec.loader.exec_module(helper)
helper.archive_files(ROOT / 'android/app/build/outputs/androidTest-results/connected/debug', run / 'results', started)
xmls = list((run / 'results').rglob('TEST-*.xml'))
tests = helper.test_summary(xmls)
captures = helper.extract_usability_captures(list((run / 'results').rglob('logcat-*.txt')), run / 'captures')
entries = []
for number, slug, title in ((1, 'advanced-memory-collapsed', '高级记忆收起'), (2, 'advanced-memory-expanded', '高级记忆展开'), (3, 'advanced-memory-disabled', '总开关关闭后置灰')):
    actual = run / 'captures' / (slug + '.png')
    present = actual in captures
    entries.append({'acc_id': f'ACC-MEMORY-{number:02}', 'module': title,
                    'status': 'review_pending' if present and result.returncode == 0 else 'failed',
                    'impl_ref': str(actual.relative_to(ROOT)), 'viewport': {'width': 390, 'height': 844},
                    'generated_at': now.isoformat(), 'run_manifest': str((run / 'manifest.yaml').relative_to(ROOT)),
                    'verification': {'scope': '原生折叠栏目、独立开关、总开关禁用和真实记忆页设置；截图来自固定390×844组件夹具'}})
sources = [ROOT / 'android/app/src/main/java/org/openrailfanai/app/AdvancedMemoryOptions.kt',
           ROOT / 'android/app/src/androidTest/java/org/openrailfanai/app/AdvancedMemoryInteractionTest.kt']
sources += [ROOT / ('backend/app/memory_v2/' + name + '.py') for name in ('store', 'advanced_store', 'automatic', 'sessions', 'context', 'capabilities')]
apk = ROOT / 'android/app/build/outputs/apk/debug/app-debug.apk'
manifest = {'status': 'review_pending' if result.returncode == 0 else 'failed', 'tests': tests, 'entries': entries,
            'apk_sha256': sha256(apk.read_bytes()).hexdigest() if apk.exists() else None,
            'source_sha256': {str(p.relative_to(ROOT)): sha256(p.read_bytes()).hexdigest() for p in sources}}
(run / 'manifest.yaml').write_text(yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False))
save_indices(entries)
print(json.dumps({'run': str(run.relative_to(ROOT)), 'status': manifest['status'], 'tests': tests}, ensure_ascii=False))
raise SystemExit(result.returncode or (0 if tests['passed'] == 2 and len(captures) == 3 else 1))
