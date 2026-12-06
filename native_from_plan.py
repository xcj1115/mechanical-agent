"""Build and verify a native SolidWorks part from an already-reviewed 建模执行记录.json (no model calls).

Usage: python native_from_plan.py <source.pdf|image> <建模执行记录.json> <output_dir>
Prints one JSON line {"ok": bool, ...} on stdout. Must run on the interactive desktop (WinSta0\\Default).
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parent))

from connections import WorkbenchError  # noqa: E402
from native_execution import run_native  # noqa: E402


def main(argv):
    source, plan_path, output = (Path(a) for a in argv[1:4])
    plan = json.loads(plan_path.read_text(encoding='utf-8'))
    events = []
    if plan.get('kind') == 'assembly_manifest':
        from native_assembly import make_assembly
        try:
            report = make_assembly(plan, output, event=lambda label, detail='': events.append({'label': label, 'detail': str(detail)[:400]}))
        except WorkbenchError as error:
            print(json.dumps({'ok': False, 'error': str(error), 'events': events[-30:]}, ensure_ascii=False))
            return 1
        print(json.dumps({**report, 'events': events[-30:]}, ensure_ascii=False, default=str))
        return 0
    if plan.get('kind') == 'parallel_part_modeling':
        from connections import Settings, settings_path
        from parallel_part_agents import run_parallel_part_agents
        from workflows import resolve_routes
        try:
            prefs = Settings(settings_path())
            by_id = {p.id: p for p in prefs.profiles}
            default_id = prefs.profiles[0].id if prefs.profiles else ''
            routes = resolve_routes('cad_to_sw', prefs.routes.get('cad_to_sw', {}), by_id, default_id, 'default')
            report = run_parallel_part_agents(
                plan['tasks'], output, routes, max_workers=int(plan.get('max_workers') or 4),
                event=lambda label, detail='': events.append({'label': label, 'detail': str(detail)[:400]}),
            )
        except WorkbenchError as error:
            print(json.dumps({'ok': False, 'error': str(error), 'events': events[-30:]}, ensure_ascii=False))
            return 1
        print(json.dumps({**report, 'events': events[-40:]}, ensure_ascii=False, default=str))
        return 0
    try:
        folder, report = run_native('cad_to_sw', source, output, None, threading.Event(),
                                    lambda label, detail='': events.append({'label': label, 'detail': str(detail)[:400]}),
                                    pdf_plan=plan, live_preview=False)
    except WorkbenchError as error:
        print(json.dumps({'ok': False, 'error': str(error), 'events': events[-30:]}, ensure_ascii=False))
        return 1
    verification = report.get('verification') or {}
    print(json.dumps({
        'ok': report.get('state') not in ('blocked', 'failed') and report.get('cad_generated', False),
        'folder': str(folder), 'state': report.get('state'), 'cad_validation': report.get('cad_validation'),
        'coverage': report.get('coverage'), 'outputs': report.get('outputs'),
        'acceptance': report.get('acceptance'),
        'volume_mm3': verification.get('volume_mm3') or (verification.get('reopened') or {}).get('volume_mm3'),
        'expected_volume_mm3': plan.get('expected_volume_mm3'),
        'events': events[-30:],
    }, ensure_ascii=False, default=str))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
