# -*- mode: python ; coding: utf-8 -*-
from importlib.metadata import distribution
from pathlib import Path
import sys

notices = []
for dependency in ('ezdxf', 'pywin32', 'numpy', 'pyparsing', 'fonttools', 'typing_extensions', 'pyinstaller',
                   'pypdfium2', 'Pillow'):
    package = distribution(dependency)
    for name in package.files:
        if any(token in name.name.casefold() for token in ('license', 'copying', 'notice')):
            license_path = package.locate_file(name)
            if license_path.is_file():
                notices.append((str(license_path), str(Path('licenses') / dependency / Path(name).parent)))
python_license = Path(sys.base_prefix) / 'LICENSE.txt'
if python_license.is_file():
    notices.append((str(python_license), 'licenses/python'))

a = Analysis(
    ['desktop_engine.py'],
    datas=notices,
    hiddenimports=['win32com.client', 'attachment_text', 'api_wire', 'pdf_sheet_split',
                   'turned_shaft_drawing', 'turned_shaft_reconstruction', 'native_turned_shaft',
                   'flange_cover_drawing', 'flange_cover_reconstruction', 'native_flange_cover',
                   'notched_bushing_drawing', 'notched_bushing_reconstruction', 'native_notched_bushing',
                   'lever_handle_drawing', 'lever_handle_reconstruction', 'native_lever_handle',
                   'handwheel_drawing', 'handwheel_reconstruction', 'native_handwheel',
                   'tailstock_body_drawing', 'tailstock_body_reconstruction', 'native_tailstock_body',
                   'native_assembly', 'assembly_schema', 'assembly_verifier', 'agent_protocol', 'staged_assembly',
                   'pdf_sheet_index', 'parallel_part_agents', 'plain_ring_drawing', 'prompt_cache'],
    excludes=['tkinter', 'matplotlib', 'IPython', 'jupyter', 'pytest'],
    optimize=0,
)
a.binaries = [entry for entry in a.binaries if entry[0].lower() != 'ucrtbase.dll'
              and not entry[0].lower().startswith(('api-ms-win-crt-', 'api-ms-win-core-'))]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='CadEngine', console=True, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='CadEngine')
