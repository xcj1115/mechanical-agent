from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, call, patch

import pywintypes

import cad_sources as cad
from connections import WorkbenchError
from desktop_engine import cad_action
from native_sw import open_model
from template_exchange import select_pdf_device


class CadInterfaceTests(unittest.TestCase):
    def test_discovery_matches_registered_families_and_sorts_numerically(self):
        entries = ['AutoCAD.Application.25', 'AutoCAD.Application.25.2', 'AutoCAD.Application.25.10',
                   'AutoCAD.Application.26.0', 'AutoCAD.Application.26.preview', 'AutoCADLT.Application.26',
                   'SldWorks.Application.29', 'sldworks.application.37']
        self.assertEqual(cad._versioned_progids('AutoCAD', entries), [
            'AutoCAD.Application.26.0', 'AutoCAD.Application.25.10', 'AutoCAD.Application.25.2',
            'AutoCAD.Application.25'])
        self.assertEqual(cad._versioned_progids('SolidWorks', entries), [
            'sldworks.application.37', 'SldWorks.Application.29'])

    def test_installations_group_aliases_and_include_vendor_registry(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            programs = {}
            for key in ('older', 'default', 'vendor'):
                exe = root / key / 'acad.exe'
                exe.parent.mkdir()
                exe.touch()
                programs[key] = exe
            commands = {
                'AutoCAD.Application': f'"{programs["default"]}" /Automation',
                'AutoCAD.Application.24.3': str(programs['older']),
                'AutoCAD.Application.25.1': str(programs['default']),
                'AutoCAD.Application.26.0': str(root / 'missing' / 'acad.exe'),
            }
            versions = {programs['older']: '24.3.2', programs['default']: '25.1.60.0', programs['vendor']: '26.0.3'}
            with patch.object(cad, '_registered_command', side_effect=lambda key: commands.get(key, '')), \
                    patch.object(cad, '_vendor_executables', return_value=iter([programs['vendor'], programs['default']])), \
                    patch.object(cad, '_file_revision', side_effect=versions.get):
                records = cad.cad_installations('AutoCAD', list(commands))
            self.assertEqual([info['release'] for info, _ in records], [2026, 2027, 2024])
            self.assertEqual([info['default'] for info, _ in records], [True, False, False])
            self.assertEqual(len({info['id'] for info, _ in records}), 3)

    def test_versioned_autocad_rot_match_checks_process_identity(self):
        entries = ['AutoCAD.Application.25.1', 'AutoCAD.Application.24.3']
        unrelated, chosen = object(), object()
        with patch.object(cad, '_session_pids_by_exe', return_value=[10]), \
                patch.object(cad.pythoncom, 'GetActiveObject', side_effect=[unrelated, chosen]) as get, \
                patch.object(cad, 'CadDispatch', side_effect=lambda x: x), \
                patch.object(cad, '_cad_process_id', side_effect=[19, 10]), \
                patch.object(cad, 'diagnose_cad_process') as diagnose:
            self.assertIs(cad.running_app('AutoCAD', entries), chosen)
        self.assertEqual(get.call_args_list, [call('AutoCAD.Application.25.1'), call('AutoCAD.Application.24.3')])
        diagnose.assert_not_called()

    def test_solidworks_rot_moniker_attaches_to_the_expected_pid(self):
        bad, good, active = Mock(), Mock(), Mock()
        bad.GetDisplayName.return_value = 'SolidWorks_PID_91'
        good.GetDisplayName.return_value = '!SolidWorks_PID_42'
        rot = Mock()
        rot.EnumRunning.return_value = [bad, good]
        rot.GetObject.return_value = active
        active.invoke.return_value = 42
        with patch.object(cad, '_session_pids_by_exe', return_value=[42]), \
                patch.object(cad.pythoncom, 'GetRunningObjectTable', return_value=rot), \
                patch.object(cad.pythoncom, 'GetActiveObject') as generic, \
                patch.object(cad, 'CadDispatch', side_effect=lambda x: x):
            self.assertIs(cad.running_app('SolidWorks'), active)
        rot.GetObject.assert_called_once_with(good)
        active.invoke.assert_called_once_with('GetProcessID')
        generic.assert_not_called()

    def test_multiple_instances_block_com_attachment_and_version_launch(self):
        diagnostic = {'detail': '检测到 2 个 SolidWorks 实例', 'reason': 'multi_instance'}
        with patch.object(cad, '_session_pids_by_exe', return_value=[10, 11]), \
                patch.object(cad, 'diagnose_cad_process', return_value=diagnostic), \
                patch.object(cad.pythoncom, 'GetActiveObject') as rot:
            with self.assertRaisesRegex(WorkbenchError, '2 个 SolidWorks'):
                cad.running_app('SolidWorks')
            with self.assertRaisesRegex(WorkbenchError, '已有运行中的实例'):
                cad.cad_launch_target('SolidWorks', '0' * 20)
        rot.assert_not_called()

    def test_launch_uses_registered_binary_for_selected_version(self):
        default = ({'id': 'a' * 20, 'label': 'AutoCAD 2026'}, Path(r'D:\CAD2026\acad.exe'))
        selected = ({'id': 'b' * 20, 'label': 'AutoCAD 2024'}, Path(r'D:\CAD2024\acad.exe'))
        with patch.object(cad, '_session_pids_by_exe', return_value=[]), \
                patch.object(cad, 'cad_installations', return_value=[default, selected]), \
                patch('desktop_engine.subprocess.Popen') as popen:
            self.assertEqual(cad.cad_launch_target('AutoCAD'), default)
            with self.assertRaisesRegex(WorkbenchError, '未找到所选'):
                cad.cad_launch_target('AutoCAD', '0' * 20)
            result = cad_action('cad-launch', {'name': 'AutoCAD', 'installationId': 'b' * 20})
        self.assertIn('AutoCAD 2024', result['message'])
        self.assertEqual(popen.call_args.args, ([str(selected[1])],))
        self.assertEqual(popen.call_args.kwargs['cwd'], selected[1].parent)

    def test_objectdbx_and_exchange_formats_follow_running_revision(self):
        for revision, major, format_args in (
            ('R20.1.1', 20, ('AC1027', 60, 61)),
            ('25.1s (LMS Tech)', 25, ('AC1032', 64, 65)),
            ('26.0', 26, ('AC1032', 64, 65)),
        ):
            with self.subTest(revision=revision):
                app, db = Mock(), Mock()
                app.invoke.side_effect = [revision, db, revision]
                target = Path('source.dwg')
                self.assertIs(cad.objectdbx(app, target), db)
                app.invoke.assert_any_call('GetInterfaceObject', f'ObjectDBX.AxDbDocument.{major}')
                db.invoke.assert_called_once_with('Open', str(target), returns=False)
                self.assertEqual(cad.autocad_exchange_format(app), format_args)

    def test_pdf_device_requires_exact_media_and_uses_legacy_fallback(self):
        modern, legacy = 'AutoCAD PDF (General Documentation).pc3', 'DWG To PDF.pc3'
        layout = Mock()
        media = 'A3-exact-media'
        layout.invoke.side_effect = [(modern, legacy), None, ('A4',), None, (media,)]
        self.assertEqual(select_pdf_device(layout, media, 'A3'), legacy)
        self.assertEqual(layout.put.call_args_list, [call('ConfigName', modern), call('ConfigName', legacy)])
        layout.invoke.side_effect = [(legacy,), pywintypes.com_error()]
        with self.assertRaisesRegex(WorkbenchError, '缺少 A3'):
            select_pdf_device(layout, media, 'A3')

    def test_future_solidworks_document_cannot_supply_native_evidence(self):
        spec, app = Mock(), Mock()
        app.optional.return_value = False
        spec.invoke.side_effect = [0x2000, 0]
        app.invoke.side_effect = [None, spec, None]
        with self.assertRaisesRegex(WorkbenchError, '较新版本'), open_model(app, Path('future.SLDPRT')):
            self.fail('a future-version file must not enter the feature reader')
        self.assertEqual(app.put.call_args_list, [call('CommandInProgress', True), call('CommandInProgress', False)])

        path = Path.cwd() / 'future.SLDPRT'
        extension, doc, app = Mock(), Mock(), Mock()
        extension.optional.return_value = True
        doc.invoke.side_effect = [str(path), False, extension]
        app.invoke.return_value = doc
        with self.assertRaisesRegex(WorkbenchError, '较新版本'), open_model(app, path):
            self.fail('a partially open future-version file must not supply native features')
        extension.optional.assert_called_once_with('IsFutureVersion', False)
        extension.invoke.assert_not_called()


if __name__ == '__main__':
    unittest.main()
