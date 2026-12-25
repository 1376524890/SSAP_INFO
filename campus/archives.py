"""Expand in memory before confirmation. Never extract to a filesystem."""
from io import BytesIO
from pathlib import PurePosixPath
from secrets import token_hex
from zipfile import ZipFile, BadZipFile
import zlib

from libarchive import ArchiveError, memory_reader

from campus.files import FORMATS, MAX_FILE, MAX_BATCH

MAGIC = {".zip": b"PK\x03\x04", ".rar": b"Rar!\x1a\x07", ".7z": b"7z\xbc\xaf\x27\x1c"}
ALLOWED = FORMATS | {".png", ".jpg", ".jpeg", ".webp"}


def members(suffix, content):
    if suffix == ".zip":
        # Chinese Windows archives without the UTF-8 flag normally use GBK.
        with ZipFile(BytesIO(content), metadata_encoding="gb18030") as archive:
            for info in archive.infolist():
                if info.flag_bits & 1 or (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ValueError("压缩包包含加密文件或链接")
                if not info.is_dir():
                    with archive.open(info) as member:
                        yield info.orig_filename, info.file_size, iter(lambda: member.read(65536), b"")
        return
    with memory_reader(content, filter_name="none") as archive:
        for entry in archive:
            if entry.isdir:
                continue
            if not entry.isreg or entry.linkpath or not isinstance(entry.pathname, str):
                raise ValueError("压缩包包含链接、特殊文件或无法读取的文件名")
            yield entry.pathname, entry.size, entry.get_blocks()


def unpack(filename, content, limit=40):
    suffix = PurePosixPath(filename).suffix.lower()
    if suffix not in MAGIC or not content.startswith(MAGIC[suffix]) or len(content) > MAX_FILE:
        raise ValueError(f"请选择不超过 {MAX_FILE // 1024 // 1024} MiB 的 ZIP、RAR 或 7Z 压缩包")
    files, ignored, names = [], [], set()
    total = 0
    try:
        for count, (raw, size, blocks) in enumerate(members(suffix, content), 1):
            path = PurePosixPath(raw.replace(chr(92), "/"))
            if (count > 256 or path.is_absolute() or ".." in path.parts or ":" in raw or '"' in raw or not raw.isprintable()
                    or not path.name or len(raw) > 360):
                raise ValueError("压缩包文件过多或路径无效")
            if size is None or not 0 <= size <= MAX_FILE or total + size > MAX_BATCH:
                raise ValueError(f"解压后单份限 {MAX_FILE // 1024 // 1024} MiB，合计限 {MAX_BATCH // 1024 // 1024} MiB")
            total += size
            data = bytearray()
            for block in blocks:
                if len(data) + len(block) > size:
                    raise ValueError("解压后的文件大小与声明不符")
                data.extend(block)
            if len(data) != size:
                raise ValueError("压缩包数据不完整")
            if "__MACOSX" in path.parts or path.name.startswith(("~$", "._")) or path.name == ".DS_Store":
                continue
            if path.suffix.lower() not in ALLOWED or not data:
                ignored.append(str(path))
                continue
            if len(files) >= limit:
                raise ValueError("解压后本批超过 40 项，请分批上传")
            name = " · ".join(path.parts)
            if len(name) > 180 or name.casefold() in names:
                raise ValueError("解压后文件名称重复或超过 180 个字符")
            names.add(name.casefold())
            files.append((name, bytes(data)))
    except (BadZipFile, ArchiveError, UnicodeError, NotImplementedError, zlib.error, EOFError) as error:
        raise ValueError("压缩包已损坏、加密或压缩方式不受支持") from error
    if not files:
        raise ValueError("压缩包内没有支持的非空资料")
    return files, ignored


def multipart(files, ignored):
    # Let the browser show and remove individual members before any ticket is created.
    boundary = token_hex(24)
    def chunks():
        for name, data in files:
            yield (f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\n'
                   'Content-Type: application/octet-stream\r\n\r\n').encode()
            yield data
            yield b"\r\n"
        for name in ignored:
            yield f'--{boundary}\r\nContent-Disposition: form-data; name="ignored"\r\n\r\n{name}\r\n'.encode()
        yield f'--{boundary}--\r\n'.encode()
    return chunks(), "multipart/form-data; boundary=" + boundary
