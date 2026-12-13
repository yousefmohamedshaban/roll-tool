# -*- mode: python ; coding: utf-8 -*-
# ---------------------------------------------------------------------------
# بناء أداة الرول إلى ملف تنفيذي واحد (exe) بنافذة، من غير نافذة سوداء.
#
# الخطوات عندك على ويندوز:
#   1) حط الملف ده (RollTool.spec) جنب ملف البرنامج، وخلي اسمه roll_tool.py
#      (لو سمّيته اسم تاني، غيّر السطر SCRIPT تحت).
#   2) افتح cmd في نفس المجلد واكتب:
#          pip install --upgrade pyinstaller pillow
#          pyinstaller --clean --noconfirm RollTool.spec
#   3) الناتج: dist\RollTool.exe — ملف واحد، دوس عليه يفتح على طول.
#
# لو عندك PyInstaller قديم (5.x) استخدم الأمر ده بدل الملف:
#   pyinstaller --clean --noconfirm --onefile --windowed --name RollTool ^
#               --hidden-import PIL._tkinter_finder roll_tool.py
# ---------------------------------------------------------------------------

SCRIPT = 'roll_tool.py'      # اسم ملف البرنامج جنب الملف ده
NAME = 'RollTool'            # اسم الملف الناتج: dist\RollTool.exe
ICON = None                  # لو عندك أيقونة: ICON = 'app.ico'

a = Analysis(
    [SCRIPT],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=['PIL._tkinter_finder'],      # Pillow + tkinter محتاجين السطر ده
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[                                  # مكاتب مش مستخدمة — بتصغّر الملف
        'numpy', 'scipy', 'pandas', 'matplotlib',
        'PyQt5', 'PySide2', 'PySide6', 'IPython', 'pytest',
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    getattr(a, 'zipfiles', []),
    a.datas,
    [],
    name=NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,                              # من غير نافذة سوداء
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=ICON,
)
