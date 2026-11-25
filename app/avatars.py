import base64
import shutil
from pathlib import Path
from typing import List, Optional, Tuple

MAX_AVATAR_BYTES = 8 * 1024 * 1024
EXT_TO_MIME = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
}


def detect_image_ext(raw: bytes) -> Optional[str]:
    if not raw or len(raw) < 8:
        return None
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if raw[:4] == b"RIFF" and len(raw) >= 12 and raw[8:12] == b"WEBP":
        return "webp"
    return None


def decode_image_data_uri(data_uri: str) -> Tuple[bytes, str]:
    b64_str = (data_uri or "").strip()
    if ";base64," in b64_str:
        _, b64_str = b64_str.split(";base64,", 1)
    try:
        raw = base64.b64decode(b64_str)
    except Exception as exc:
        raise ValueError(f"Invalid base64 image data: {exc}")
    if len(raw) > MAX_AVATAR_BYTES:
        raise ValueError(f"Avatar image exceeds {MAX_AVATAR_BYTES // (1024 * 1024)}MB limit")
    ext = detect_image_ext(raw)
    if not ext:
        raise ValueError("Unsupported image format (use PNG, JPEG, WebP, or GIF)")
    return raw, ext


def delete_avatar_file(avatars_dir: Path, stem: str, filename: str = "") -> None:
    candidates: List[Path] = []
    if filename:
        p = (avatars_dir / Path(filename).name).resolve()
        if p.parent == avatars_dir.resolve():
            candidates.append(p)
    for match in avatars_dir.glob(f"{stem}.*"):
        candidates.append(match)
    for path in candidates:
        try:
            if path.exists() and path.is_file():
                path.unlink()
        except Exception:
            pass


def save_avatar_file(avatars_dir: Path, stem: str, avatar_data: str) -> str:
    raw, ext = decode_image_data_uri(avatar_data)
    delete_avatar_file(avatars_dir, stem)
    filename = f"{stem}.{ext}"
    (avatars_dir / filename).write_bytes(raw)
    return filename


def copy_avatar_file(avatars_dir: Path, src_filename: str, dest_stem: str) -> str:
    if not src_filename:
        return ""
    src_path = (avatars_dir / Path(src_filename).name).resolve()
    if src_path.parent != avatars_dir.resolve() or not src_path.exists():
        return ""
    ext = src_path.suffix.lstrip(".").lower() or "png"
    delete_avatar_file(avatars_dir, dest_stem)
    dest_name = f"{dest_stem}.{ext}"
    shutil.copy2(src_path, avatars_dir / dest_name)
    return dest_name


def resolve_avatar_path(avatars_dir: Path, filename: str) -> Optional[Path]:
    if not filename:
        return None
    path = (avatars_dir / Path(filename).name).resolve()
    if path.parent != avatars_dir.resolve() or not path.exists() or not path.is_file():
        return None
    return path


def read_avatar_data_uri(avatars_dir: Path, filename: str) -> Optional[str]:
    path = resolve_avatar_path(avatars_dir, filename)
    if not path:
        return None
    raw = path.read_bytes()
    ext = path.suffix.lstrip(".").lower()
    mime = EXT_TO_MIME.get(ext, "image/png")
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{b64}"
