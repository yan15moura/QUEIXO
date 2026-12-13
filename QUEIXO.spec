# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

root = Path(SPECPATH).resolve()
data = [
    (str(root / name), ".")
    for name in ("vitoria.gif", "tempo-limite.gif", "erro-saida.png", "questoes.sqlite")
]
data += [(str(root / name), name) for name in ("MinGW64", "debugger")]

analysis = Analysis(
    [str(root / "QUEIXO.pyw")],
    pathex=[str(root)],
    datas=data,
)
archive = PYZ(analysis.pure)
exe = EXE(
    archive,
    analysis.scripts,
    analysis.binaries,
    analysis.datas,
    [],
    name="QUEIXO",
    console=False,
    upx=False,
)
