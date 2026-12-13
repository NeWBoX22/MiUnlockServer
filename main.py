"""Ponto de entrada único para painéis que rodam UM arquivo Python (Pterodactyl, etc.).

No painel, deixe o "arquivo de inicialização" (PY_FILE) como `main.py`.
Ele instala as dependências se faltarem, guarda os dados na pasta `data/` ao lado deste arquivo,
lê o `config.json` da mesma pasta e sobe o bot do Discord junto com o envio automático.
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

os.environ.setdefault("MIUNLOCK_HOME", str(ROOT / "data"))  # sessões, logs e estado
if (ROOT / "config.json").exists():
    os.environ.setdefault("MIUNLOCK_CONFIG", str(ROOT / "config.json"))


def ensure_dependencies() -> None:
    try:
        import discord  # noqa: F401
        import requests  # noqa: F401
        import cryptography  # noqa: F401
        return
    except ImportError:
        pass
    print("Instalando dependências (requirements.txt)…", flush=True)
    cmd = [sys.executable, "-m", "pip", "install", "-U", "-r", str(ROOT / "requirements.txt")]
    if subprocess.call(cmd) != 0:  # alguns painéis só aceitam instalação no diretório do usuário
        subprocess.check_call(cmd + ["--user"])
    import importlib
    importlib.invalidate_caches()


if __name__ == "__main__":
    ensure_dependencies()
    from miunlock_server.cli import main

    raise SystemExit(main(["bot"]))
