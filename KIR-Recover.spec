# Builds two versions into dist/ with:  python build.py
#   KIR Recover.exe       one file. Unpacks itself into the temp folder on C: at every start.
#   KIR Recover USB/      a folder. Unpacks nothing, so it is safer for recovering from C:.

a = Analysis(
    ["kir_recover/__main__.py"],
    pathex=["."],
    excludes=["tkinter", "numpy", "PIL", "pytest", "unittest", "pydoc", "PySide6.QtNetwork",
              "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtPdf", "PySide6.QtOpenGL"],
)
unused = ("opengl32sw", "qt6quick", "qt6qml", "qt6pdf", "qt6network", "qt6opengl", "qt6virtualkeyboard",
          "translations", "qtvirtualkeyboard", "networkinformation", "\\tls\\")
keep = lambda item: not any(u in item[0].lower() for u in unused)
a.binaries = [b for b in a.binaries if keep(b)]
a.datas = [d for d in a.datas if keep(d)]
pyz = PYZ(a.pure)
look = dict(console=False, uac_admin=True, icon="build/app.ico", upx=False)
single = EXE(pyz, a.scripts, a.binaries, a.datas, name="KIR Recover", **look)
portable = EXE(pyz, a.scripts, exclude_binaries=True, name="KIR Recover USB", **look)
COLLECT(portable, a.binaries, a.datas, name="KIR Recover USB", upx=False)
