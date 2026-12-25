"""
Aether Download Accelerator - Automatic File Categories
Clasifica archivos por extensión en subcarpetas organizadas dentro del directorio base.
"""

import os
from typing import Dict, Optional

_COMPOUND_EXTENSIONS: Dict[str, str] = {
    ".tar.gz": "Comprimidos",
    ".tar.xz": "Comprimidos",
    ".tar.bz2": "Comprimidos",
    ".tar.zst": "Comprimidos",
}

_EXTENSION_CATEGORIES: Dict[str, str] = {
    # Videos
    ".mp4": "Videos",
    ".mkv": "Videos",
    ".webm": "Videos",
    ".mov": "Videos",
    ".avi": "Videos",
    ".flv": "Videos",
    ".m4v": "Videos",
    ".ts": "Videos",
    # Audio
    ".mp3": "Audio",
    ".flac": "Audio",
    ".wav": "Audio",
    ".ogg": "Audio",
    ".m4a": "Audio",
    ".opus": "Audio",
    ".aac": "Audio",
    # Comprimidos
    ".zip": "Comprimidos",
    ".rar": "Comprimidos",
    ".7z": "Comprimidos",
    ".tar": "Comprimidos",
    ".gz": "Comprimidos",
    ".bz2": "Comprimidos",
    ".xz": "Comprimidos",
    ".zst": "Comprimidos",
    # Documentos
    ".pdf": "Documentos",
    ".doc": "Documentos",
    ".docx": "Documentos",
    ".xls": "Documentos",
    ".xlsx": "Documentos",
    ".ppt": "Documentos",
    ".pptx": "Documentos",
    ".txt": "Documentos",
    ".epub": "Documentos",
    ".csv": "Documentos",
    ".md": "Documentos",
    # Programas
    ".exe": "Programas",
    ".msi": "Programas",
    ".dmg": "Programas",
    ".pkg": "Programas",
    ".deb": "Programas",
    ".rpm": "Programas",
    ".appimage": "Programas",
    ".iso": "Programas",
    ".apk": "Programas",
    # Imágenes
    ".png": "Imágenes",
    ".jpg": "Imágenes",
    ".jpeg": "Imágenes",
    ".webp": "Imágenes",
    ".gif": "Imágenes",
    ".svg": "Imágenes",
    ".avif": "Imágenes",
    ".bmp": "Imágenes",
}


def classify_filename(filename: str) -> Optional[str]:
    """Retorna la categoría correspondiente a la extensión del archivo, o None si no aplica."""
    if not isinstance(filename, str):
        return None
    name = filename.strip().lower()
    if not name:
        return None

    for suffix, category in _COMPOUND_EXTENSIONS.items():
        if name.endswith(suffix):
            return category

    _, ext = os.path.splitext(name)
    if not ext:
        return None
    return _EXTENSION_CATEGORIES.get(ext)


def categorize_output_dir(base_dir: str, filename: str) -> str:
    """Devuelve `<base_dir>/<Categoría>` si la extensión coincide; de lo contrario `base_dir`."""
    category = classify_filename(filename)
    if not category:
        return base_dir
    return os.path.join(base_dir, category)
