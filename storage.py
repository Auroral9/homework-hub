import hashlib
import os
import re
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
STORAGE_DIR = Path(os.environ.get("HOMEWORK_STORAGE_DIR", BASE_DIR / "storage"))
TRASH_DIR = STORAGE_DIR / "_trash"

ALLOWED_EXT = {"pdf", "doc", "docx", "ppt", "pptx", "xls", "xlsx", "zip", "rar", "7z",
               "txt", "md", "csv", "jpg", "jpeg", "png", "gif", "mp4", "py", "java", "c", "cpp"}

PLACEHOLDERS = ["class", "code", "sid", "name", "title", "version", "date", "time", "ext"]

DEFAULT_RULE = "{code}_{sid}_{name}_{title}_v{version}{ext}"


def sanitize(text, max_len=60):
    text = str(text or "").strip()
    text = re.sub(r"[\x00-\x1f\x7f]", "", text)
    text = re.sub(r"[\\/:*?\"<>|]", "", text)
    text = re.sub(r"\s+", "_", text)
    text = re.sub(r"_+", "_", text).strip("._")
    return text[:max_len] or "untitled"


def ext_of(filename):
    return os.path.splitext(filename)[1].lower().lstrip(".")


def render_filename(rule, ctx):
    ctx = dict(ctx)
    ctx["ext"] = "." + ctx["ext"].lstrip(".") if ctx.get("ext") else ""
    result = rule
    for key in PLACEHOLDERS:
        result = result.replace("{" + key + "}", str(ctx.get(key, "")))
    result = sanitize(result, 100)
    if not os.path.splitext(result)[1] and ctx["ext"]:
        result = result + ctx["ext"]
    return result


def unique_path(path):
    if not path.exists():
        return path
    stem, suffix = os.path.splitext(path.name)
    for i in range(2, 100):
        candidate = path.with_name(f"{stem}_{i}{suffix}")
        if not candidate.exists():
            return candidate
    raise RuntimeError("无法生成唯一文件名")


def submission_dir(class_code, folder_name):
    return STORAGE_DIR / sanitize(class_code, 30) / sanitize(folder_name, 60)


def save_upload(file_storage, rel_dir, target_name):
    directory = STORAGE_DIR / rel_dir
    directory.mkdir(parents=True, exist_ok=True)
    path = unique_path(directory / target_name)
    file_storage.save(path)
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    rel_path = path.relative_to(STORAGE_DIR).as_posix()
    return {
        "stored_name": path.name,
        "rel_path": rel_path,
        "size": path.stat().st_size,
        "sha256": digest.hexdigest(),
    }


def archive_old_version(rel_path):
    source = STORAGE_DIR / rel_path
    if not source.exists():
        return
    target_dir = source.parent / "_history"
    target_dir.mkdir(parents=True, exist_ok=True)
    os.replace(source, unique_path(target_dir / source.name))


def move_to_trash(rel_path, class_code, folder_name):
    source = STORAGE_DIR / rel_path
    if not source.exists():
        return None
    target_dir = TRASH_DIR / sanitize(class_code, 30) / sanitize(folder_name, 60)
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    target = unique_path(target_dir / f"{stamp}_{source.name}")
    try:
        os.replace(source, target)
    except OSError:
        return rel_path
    return target.relative_to(STORAGE_DIR).as_posix()


def make_receipt():
    return "HW" + datetime.now().strftime("%Y%m%d%H%M%S") + os.urandom(2).hex().upper()
