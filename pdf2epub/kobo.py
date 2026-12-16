"""Read Kobo device information and copy finished books to a marked drive."""
from itertools import count
import os
from pathlib import Path
import re
import shutil
from string import ascii_uppercase
import sys
from tempfile import TemporaryDirectory


def _drive_roots():
    if os.name == "nt":
        for letter in ascii_uppercase:
            yield Path(letter + ":\\")


def find_kobo_drives() -> list[Path]:
    drives = []
    for root in _drive_roots():
        try:
            if (root / ".kobo").is_dir():
                drives.append(root)
        except OSError:
            continue
    return drives


def drive_label(root: Path) -> str:
    try:
        with (root / ".kobo" / "version").open("rb") as version:
            fields = version.readline(512).decode("ascii").strip().split(",")
    except (OSError, UnicodeError):
        return str(root)
    if (len(fields) >= 3 and re.fullmatch(r"[A-Za-z0-9-]{1,64}", fields[0])
            and re.fullmatch(r"\d+(?:\.\d+)+", fields[2])):
        return f"{root} (Serial {fields[0]}, firmware {fields[2]})"
    return str(root)


def validate_drive(drive) -> Path:
    name = str(drive)
    root = Path(name + "\\" if re.fullmatch(r"[A-Za-z]:", name) else name).absolute()
    if not (root / ".kobo").is_dir():
        raise ValueError(f"{root} has no .kobo folder. Select a connected Kobo drive.")
    return root


def _destinations(source, root):
    suffix = source.suffix
    if source.name.lower().endswith(".kepub.epub"):
        suffix = source.name[-len(".kepub.epub"):]
    stem = source.name.removesuffix(suffix)
    for number in count(1):
        name = source.name if number == 1 else f"{stem} ({number}){suffix}"
        yield root / name


def _write_book(reader, writer):
    size = os.fstat(reader.fileno()).st_size
    shutil.copyfileobj(reader, writer)
    writer.flush()
    os.fsync(writer.fileno())
    if os.fstat(writer.fileno()).st_size != size:
        raise OSError(f"Incomplete copy of {Path(reader.name).name}: size mismatch")


def _copy_windows(reader, destinations):
    import _winapi
    import ctypes
    from ctypes import wintypes
    import msvcrt

    # FILE_DISPOSITION_INFO contains a single BOOLEAN. The DELETE access right
    # allows this handle to discard its own file without looking up the name.
    disposition = ctypes.windll.kernel32.SetFileInformationByHandle
    disposition.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    disposition.restype = wintypes.BOOL
    delete_file = ctypes.c_ubyte(1)
    for path in destinations:
        try:
            # GENERIC_WRITE | DELETE, no sharing, CREATE_NEW, FILE_ATTRIBUTE_NORMAL.
            handle = _winapi.CreateFile(str(path), 0x40010000, 0, 0, 1, 0x80, 0)
        except FileExistsError:
            continue
        fd = None
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
            with os.fdopen(fd, "wb", closefd=False) as writer:
                _write_book(reader, writer)
        except BaseException:
            if not disposition(handle, 4, ctypes.byref(delete_file), ctypes.sizeof(delete_file)):
                raise ctypes.WinError()
            raise
        finally:
            if fd is None:
                _winapi.CloseHandle(handle)
            else:
                os.close(fd)
        return path


def _exclusive_rename():
    """Select a native no-overwrite rename before staging a book on the device."""
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        rename, cwd, exclusive = libc.renameat2, -100, 1  # AT_FDCWD, RENAME_NOREPLACE
    elif sys.platform == "darwin" and hasattr(libc, "renameatx_np"):
        rename, cwd, exclusive = libc.renameatx_np, -2, 4  # AT_FDCWD, RENAME_EXCL
    else:
        raise OSError("Kobo copying requires Windows or a system with exclusive rename support.")

    def publish(staged, destination):
        if rename(cwd, os.fsencode(staged), cwd, os.fsencode(destination), exclusive) != 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), str(destination))

    return publish


def copy_to_kobo(file, drive) -> Path:
    root = validate_drive(drive)
    source = Path(file)
    destinations = _destinations(source, root)
    with source.open("rb") as reader:
        if os.name == "nt":
            return _copy_windows(reader, destinations)

        # Cleanup can only remove our private file, even if another writer
        # replaces the public name during a failed copy.
        publish = _exclusive_rename()
        with TemporaryDirectory(dir=root) as staging:
            staged = Path(staging) / "book"
            with staged.open("xb") as writer:
                _write_book(reader, writer)
            for path in destinations:
                try:
                    publish(staged, path)
                except FileExistsError:
                    continue
                return path
