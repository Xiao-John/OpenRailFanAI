#!/usr/bin/env python3
"""Deterministic backend source and Main staging size; does not estimate APK size."""
from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def included(path, main=False):
    if '__pycache__' in path.parts or path.suffix == '.pyc':
        return False
    if not main:
        return True
    return (path.parts[0] != 'pipeline' and path.suffix != '.md'
            and str(path) not in {'local_inference.py','api/local_model.py','fuck_cr/shadow.py','fuck_cr/parser.py'})


def measure(main=False):
    root = ROOT / 'backend/app'
    files = sorted(p for p in root.rglob('*') if p.is_file() and included(p.relative_to(root), main))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in files:
            info = zipfile.ZipInfo(str(path.relative_to(root)), date_time=(2000,1,1,0,0,0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, path.read_bytes(), compresslevel=9)
    return {'file_count':len(files), 'source_bytes':sum(p.stat().st_size for p in files),
            'zip_deflate9_bytes':len(buffer.getvalue())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    baseline = json.loads((ROOT / 'docs/v2-backend-size-baseline.json').read_text())
    old_main = {k:v for k,v in baseline['files'].items() if k not in {'local_inference.py','api/local_model.py'}}
    current = measure(True)
    report = {'measurement':'Python source/data only; excludes dependencies, OCR resources and APK container',
              'baseline_all': {k:v for k,v in baseline.items() if k != 'files'},
              'current_all': measure(), 'current_main_payload':current,
              'baseline_main_source_bytes':sum(old_main.values()),
              'main_source_delta_bytes':current['source_bytes']-sum(old_main.values()),
              'apk_size_verified':False}
    text = json.dumps(report, ensure_ascii=False, indent=2)+'\n'
    if args.output:
        args.output.write_text(text)
    print(text)


if __name__ == '__main__':
    main()
