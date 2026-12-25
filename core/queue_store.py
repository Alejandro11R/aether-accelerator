"""
Aether Download Accelerator - Atomic Queue & Metadata Storage
Persistencia JSON transaccional con fsync, archivo temporal .bak1 y respaldo .bak2.
"""

import json
import os
import shutil
from typing import Optional


def atomic_write_json(path: str, data: dict, backup: bool = True) -> None:
    """
    Escribe `data` como JSON de forma atómica en `path`.
    1. Escribe en `<path>.bak1`, vacía buffers y hace `fsync`.
    2. Si `backup=True` y `path` existe, intenta copiarlo a `<path>.bak2`.
    3. Reemplaza atómicamente `<path>.bak1` -> `<path>` con `os.replace`.
    """
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)

    tmp_path = f"{path}.bak1"
    backup_path = f"{path}.bak2"
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass

        if backup and os.path.isfile(path):
            try:
                shutil.copy2(path, backup_path)
            except OSError:
                pass

        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def read_json_with_backup(path: str) -> Optional[dict]:
    """
    Lee un objeto JSON (dict) desde `path`, cayendo a `<path>.bak2` si el archivo
    principal no existe o está corrupto. Retorna None si ninguno es válido.
    """
    for candidate in (path, f"{path}.bak2"):
        if not os.path.isfile(candidate):
            continue
        try:
            with open(candidate, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
            if isinstance(payload, dict):
                return payload
        except (OSError, json.JSONDecodeError, ValueError):
            continue
    return None
