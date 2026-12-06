"""Read-only feature inventory for a local SolidWorks part library."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re

import pythoncom
import win32api
import win32event

from cad_sources import fingerprint, running_app
from connections import WorkbenchError, save_json
from native_sw import configuration, open_model, part_metrics
from part_evidence import part_signals
from part_rules import classify_part


def natural_name(path):
    return tuple(int(piece) if piece.isdigit() else piece.casefold()
                 for piece in re.split(r'(\d+)', path.name))


def scan(root, output, resume=False):
    by_hash = defaultdict(list)
    for path in sorted(root.rglob('*'), key=natural_name):
        if path.is_file() and path.suffix.casefold() == '.sldprt':
            by_hash[fingerprint(path)].append(path)
    if not by_hash:
        raise WorkbenchError('目录里没有 SolidWorks 零件。')
    app = running_app('SolidWorks')
    version = str(app.invoke('RevisionNumber'))
    report = {'source_root': str(root), 'files': sum(map(len, by_hash.values())),
              'unique_files': len(by_hash), 'status': 'running', 'parts': [], 'solidworks_version': version}
    cache = {}
    if resume and output.is_file():
        prior = json.loads(output.read_text(encoding='utf-8'))
        if prior.get('source_root') == str(root) and prior.get('solidworks_version') == version:
            cache = {entry['sha256']: entry for entry in prior['parts']
                     if entry['status'] in {'read', 'no_solid', 'invalid_solid'}}
    output.parent.mkdir(parents=True, exist_ok=True)
    for digest, copies in by_hash.items():
        source = copies[0]
        names = [path.relative_to(root).as_posix() for path in copies]
        if digest in cache and cache[digest]['files'][0] == names[0]:
            entry = {**cache[digest], 'files': names}
        else:
            entry = {'files': names, 'sha256': digest}
            inspect_part(app, source, entry)
        if any(fingerprint(path) != digest for path in copies):
            entry.update(status='unread', error='读取期间源文件发生变化。')
        if entry['status'] == 'read':
            entry['part_families'] = classify_part(entry['geometry'], entry['signals'])
        report['parts'].append(entry)
        save_json(output, report)
    report['status'] = 'finished'
    save_json(output, report)


def inspect_part(app, source, entry):
    try:
        with open_model(app, source, allow_readonly_load_update=True, allow_pending_rebuild=True) as (doc, load):
            config = configuration(doc)
            entry.update(configuration=config, load=load)
            if load['needs_rebuild']:
                raise WorkbenchError('活动配置需要在源软件中重建并保存后才能读取几何。')
            signals = part_signals(doc)
            solid_bodies = doc.invoke('GetBodies2', 0, False) or ()
            sheet_bodies = doc.invoke('GetBodies2', 1, False) or ()
            status, geometry = 'read', {'body_count': len(solid_bodies)}
            if not solid_bodies:
                status = 'no_solid'
            else:
                try:
                    geometry = part_metrics(doc, expect_one=False)
                except WorkbenchError as error:
                    status = 'invalid_solid'
                    entry['error'] = str(error)
            if (configuration(doc) != config
                    or bool(doc.invoke('GetSaveFlag')) != load['readonly_session_update']):
                raise WorkbenchError('读取期间配置或保存状态发生变化。')
            entry.update(status=status, signals=signals, geometry=geometry, sheet_body_count=len(sheet_bodies))
    except (OSError, WorkbenchError, pythoncom.com_error) as error:
        entry.update(status='unread', error=str(error))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('library', type=Path)
    parser.add_argument('report', type=Path)
    parser.add_argument('--resume', action='store_true', help='Reuse native evidence for unchanged files.')
    args = parser.parse_args()
    mutex = win32event.CreateMutex(None, False, r'Local\CADWorkbenchNative')
    pythoncom.CoInitialize()
    held = False
    try:
        held = win32event.WaitForSingleObject(mutex, 0) in (0, 128)
        if not held:
            raise WorkbenchError('另一项本地 CAD 执行正在运行。')
        scan(args.library.resolve(), args.report.resolve(), args.resume)
    finally:
        if held:
            win32event.ReleaseMutex(mutex)
        win32api.CloseHandle(mutex)
        pythoncom.CoUninitialize()


if __name__ == '__main__':
    main()
