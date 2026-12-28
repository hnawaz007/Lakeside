# PyInstaller recipe for the Lakeside server (run from the desktop folder: npm run backend)
from PyInstaller.utils.hooks import collect_all, collect_submodules
import os
root = os.path.abspath(os.path.join(SPECPATH, '..'))
datas, binaries, hidden = [], [], []
for pkg in ('polars', 'duckdb', 'fastexcel', 'sqlglot', 'uvicorn', 'multipart'):
    try:
        d, b, h = collect_all(pkg); datas += d; binaries += b; hidden += h
    except Exception as e:
        print('skip', pkg, e)
hidden += collect_submodules('uvicorn') + ['charts', 'dash', 'eda', 'engine', 'erd', 'execlog', 'lineage', 'llm', 'models', 'verify', 'httpx',
           'tkinter', 'tkinter.filedialog']   # the file dialog loads tkinter through exec(), so PyInstaller cannot see it
datas += [(os.path.join(root, 'static'), 'static')]
a = Analysis([os.path.join(root, 'app.py')], pathex=[root], datas=datas, binaries=binaries, hiddenimports=hidden,
             excludes=['botocore', 'boto3', 's3transfer', 'PIL', 'matplotlib', 'IPython', 'jupyter', 'notebook', 'pytest', 'scipy'])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='lakeside-server', console=True, icon=os.path.join(SPECPATH, 'build', 'icon.ico'))
coll = COLLECT(exe, a.binaries, a.datas, name='lakeside-server')
