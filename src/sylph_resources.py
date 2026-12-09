#!/usr/bin/python3
"""Explicit immutable members, full-root verification and descriptor-relative I/O."""
import argparse
import contextlib
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from urllib.parse import urlsplit

CATALOG = Path("/opt/sylph/share/db/catalog.json")
RESERVE = 64 * 1024 * 1024
VERSION = "sylph-db 1.1.0-r1"
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def fail(message):
    raise ValueError(message)


def digest(path, algorithm="sha256"):
    with open_file(path) as fd:
        return hash_fd(fd, algorithm)


def identity(value):
    return value.st_dev, value.st_ino


def stable(value):
    return identity(value), value.st_size, value.st_mtime_ns, value.st_ctime_ns


def hash_fd(fd, algorithm="sha256"):
    before = os.fstat(fd)
    result = hashlib.new(algorithm)
    os.lseek(fd, 0, os.SEEK_SET)
    for block in iter(lambda: os.read(fd, 8 * 1024 * 1024), b""):
        result.update(block)
    if stable(before) != stable(os.fstat(fd)):
        fail("file changed during integrity verification")
    return result.hexdigest()


@contextlib.contextmanager
def open_directory(path):
    """Walk every parent with O_NOFOLLOW, then keep the actual directory open."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        fail("require an absolute physical path without '..'")
    fd = os.open("/", DIR_FLAGS)
    try:
        for part in path.parts[1:]:
            new = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = new
        yield fd
    finally:
        os.close(fd)


@contextlib.contextmanager
def open_file(path):
    path = Path(path).absolute()
    with open_directory(path.parent) as parent:
        fd = os.open(path.name, FILE_FLAGS, dir_fd=parent)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                fail("input must be a regular non-symlink file")
            yield fd
        finally:
            os.close(fd)


def check_dir(fd, writable=False, mode=None):
    info = os.fstat(fd)
    if info.st_mode & 0o022 or (mode is not None and stat.S_IMODE(info.st_mode) != mode):
        fail("directory permission drift or group/world writable root")
    if writable and info.st_uid != os.geteuid():
        fail("installer must own root/cache")


def read_at(fd, name, limit=1024 * 1024, mode=0o644):
    child = os.open(name, FILE_FLAGS, dir_fd=fd)
    try:
        before = os.fstat(child)
        if not stat.S_ISREG(before.st_mode) or stat.S_IMODE(before.st_mode) != mode:
            fail(f"not a regular file with expected permissions: {name}")
        if before.st_size > limit:
            fail(f"oversized metadata: {name}")
        value = os.read(child, limit + 1)
        if len(value) != before.st_size or stable(before) != stable(os.fstat(child)):
            fail(f"metadata changed while reading: {name}")
        return value
    finally:
        os.close(child)


def write_at(fd, name, value, mode):
    child = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=fd)
    try:
        os.fchmod(child, mode)
        with os.fdopen(os.dup(child), "wb") as handle:
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
        return identity(os.fstat(child))
    finally:
        os.close(child)


def exists_at(fd, name):
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def list_at(fd):
    # Open a fresh enumeration handle anchored to the same directory inode.
    # A handle opened before creation can return an initial stale empty listing
    # on some tmpfs/VM stacks; never treat that as the current inventory.
    current = os.open(".", DIR_FLAGS, dir_fd=fd)
    try:
        return sorted(os.listdir(current))
    finally:
        os.close(current)


def assert_live(path, fd):
    with open_directory(path) as live:
        if identity(os.fstat(fd)) != identity(os.fstat(live)):
            fail("installation parent/root changed; retained transaction for diagnosis")


def unlink_owned(fd, name, expected):
    value = exists_at(fd, name)
    if value is None or identity(value) != expected or not stat.S_ISREG(value.st_mode):
        fail(f"transaction file changed; retained rather than removed: {name}")
    os.unlink(name, dir_fd=fd)


def identifier(value):
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,95}", value) or ".." in value:
        fail("invalid member ID")
    return value


def regular(path):
    with open_file(path):
        pass


def safe_directory(path, writable=False):
    with open_directory(path) as fd:
        check_dir(fd, writable)


def verify(member, expected_id):
    with open_directory(member) as fd:
        return verify_fd(fd, expected_id)


def verify_fd(fd, expected_id):
    check_dir(fd, mode=0o755)
    before = {n: stable(os.stat(n, dir_fd=fd, follow_symlinks=False)) for n in list_at(fd)}
    raw = read_at(fd, "manifest.json")
    if read_at(fd, "READY").decode().strip() != hashlib.sha256(raw).hexdigest():
        fail("manifest/READY mismatch; refusing incomplete or changed member")
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("schema") != 1 or data.get("id") != expected_id:
        fail("manifest schema/member identity mismatch")
    filename = data.get("file")
    if filename not in ("database.syldb", "database.syl2db"):
        fail("invalid database filename")
    if set(list_at(fd)) != {filename, "manifest.json", "READY", "RESOURCE_LICENSE.txt"}:
        fail("unexpected/missing member files")
    for key in ("source", "source_identity", "prepared_with", "created_utc"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            fail(f"missing member provenance: {key}")
    if type(data.get("size")) is not int or data["size"] <= 0:
        fail("invalid database size")
    integrity = data.get("source_integrity", {})
    if not isinstance(integrity, dict):
        fail("invalid source integrity record")
    algorithm = integrity.get("algorithm")
    if algorithm not in ("md5", "sha256") or not re.fullmatch(
            "[0-9a-f]{%d}" % (32 if algorithm == "md5" else 64), str(integrity.get("checksum", ""))):
        fail("invalid source integrity")
    database = os.open(filename, FILE_FLAGS, dir_fd=fd)
    try:
        meta = os.fstat(database)
        if not stat.S_ISREG(meta.st_mode) or stat.S_IMODE(meta.st_mode) != 0o644:
            fail(f"database type/permission drift: mode={oct(meta.st_mode)} expected regular 0644")
        if meta.st_size != data["size"] or hash_fd(database) != data.get("sha256"):
            fail("database size/SHA256 mismatch")
        if hash_fd(database, algorithm) != integrity["checksum"]:
            fail("source checksum mismatch")
    finally:
        os.close(database)
    notice = read_at(fd, "RESOURCE_LICENSE.txt")
    if not notice.strip() or hashlib.sha256(notice).hexdigest() != data.get("license_sha256"):
        fail("resource notice checksum mismatch")
    after = {n: stable(os.stat(n, dir_fd=fd, follow_symlinks=False)) for n in list_at(fd)}
    if before != after:
        fail("member changed during verification")
    return data


def verify_root_fd(fd, require_members=True):
    check_dir(fd)
    records = {}
    entries = list_at(fd)
    for name in entries:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if name == ".sylph.lock":
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.fstat(fd).st_uid or stat.S_IMODE(info.st_mode) != 0o600:
                fail("invalid persistent lock file")
            continue
        if name == ".downloads" or re.fullmatch(r"\.stage-[a-z0-9][a-z0-9._-]*-[0-9a-f]{32}", name):
            if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) not in (0o700, 0o755):
                fail(f"unsafe transaction/cache entry: {name}")
            # Private staging is recovery evidence, never a published member or cleanup target.
            continue
        identifier(name)
        child = os.open(name, DIR_FLAGS, dir_fd=fd)
        try:
            records[name] = verify_fd(child, name)
            if identity(os.stat(name, dir_fd=fd, follow_symlinks=False)) != identity(os.fstat(child)):
                fail("member directory replaced during verification")
        finally:
            os.close(child)
    if require_members and not records:
        fail("no complete database members in selected root")
    after = list_at(fd)
    if entries != after:
        fail(f"root membership changed during verification: before={entries!r}, after={after!r}")
    return records


def verify_root(root, require_members=True):
    with open_directory(root) as fd:
        records = verify_root_fd(fd, require_members)
        assert_live(root, fd)
        return records


def run_download(argv, pass_fds=()):
    # Capture a bounded tail even when curl writes many retry/progress messages.
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(argv, stdout=output, stderr=subprocess.STDOUT,
                                   pass_fds=pass_fds, start_new_session=True)
        try:
            status = process.wait()
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        if status:
            output.seek(max(0, output.tell() - 32768))
            tail = output.read().decode(errors="replace").splitlines()[-80:]
            print(f"sylph-db: stage=download exit={status}", file=sys.stderr)
            print("\n".join(tail), file=sys.stderr)
            raise SystemExit(status)


@contextlib.contextmanager
def locked_root(root):
    # A persistent file + kernel lock has no mkdir-to-trap window and no stale
    # PID heuristics. Never unlink it: another process may already hold its fd.
    with open_directory(root) as rfd, contextlib.ExitStack() as stack:
        check_dir(rfd, writable=True)
        lock = os.open(".sylph.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                       0o600, dir_fd=rfd)
        stack.callback(os.close, lock)
        meta = os.fstat(lock)
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_uid != os.geteuid() or stat.S_IMODE(meta.st_mode) != 0o600:
            fail("unsafe persistent lock file")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fail("installation lock active; retry after the other installer finishes")
        assert_live(root, rfd)
        yield rfd


def install(root, item, local_source=None):
    root = Path(root)
    name = identifier(item["id"])
    with locked_root(root) as rfd, contextlib.ExitStack() as stack:
        records = verify_root_fd(rfd, False)
        if name in records:
            current = records[name]
            if (current["source_identity"] != item["source_identity"] or
                    current["size"] != item["size"] or
                    current["source_integrity"] != {"algorithm": item["algorithm"], "checksum": item["checksum"]} or
                    current["license_sha256"] != hashlib.sha256(item["notice"].encode()).hexdigest()):
                fail("existing ID has different identity; use a new member ID")
            print(f"already complete: {root / name}")
            return current
        if exists_at(rfd, ".downloads") is None:
            os.mkdir(".downloads", 0o700, dir_fd=rfd)
        cfd = os.open(".downloads", DIR_FLAGS, dir_fd=rfd)
        stack.callback(os.close, cfd)
        check_dir(cfd, True, 0o700)
        blob_name, identity_name = name + ".part", name + ".identity"
        if exists_at(cfd, identity_name) is None:
            if exists_at(cfd, blob_name) is not None:
                fail("orphan partial without identity; retained for diagnosis")
            write_at(cfd, identity_name, item["source_identity"].encode(), 0o600)
        elif read_at(cfd, identity_name, mode=0o600).decode() != item["source_identity"]:
            fail("partial cache identity mismatch; retained")
        identity_inode = identity(os.stat(identity_name, dir_fd=cfd, follow_symlinks=False))
        blob = os.open(blob_name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=cfd)
        stack.callback(os.close, blob)
        meta = os.fstat(blob)
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_uid != os.geteuid() or stat.S_IMODE(meta.st_mode) != 0o600:
            fail("unsafe partial file; retained")
        blob_inode = identity(meta)
        if meta.st_size > item["size"]:
            fail("oversized partial file; retained")
        free = os.fstatvfs(rfd)
        if free.f_bavail * free.f_frsize < item["size"] - meta.st_size + RESERVE:
            fail(f"insufficient space; need remaining bytes plus {RESERVE} bytes reserve")
        if local_source is not None:
            with open_file(local_source) as source:
                if os.fstat(source).st_size != item["size"] or hash_fd(source, item["algorithm"]) != item["checksum"]:
                    fail("local source integrity mismatch")
                # Verify the cached prefix before resuming a local copy.
                os.lseek(source, 0, os.SEEK_SET)
                os.lseek(blob, 0, os.SEEK_SET)
                remaining = meta.st_size
                while remaining:
                    amount = min(8 * 1024 * 1024, remaining)
                    if os.read(source, amount) != os.read(blob, amount):
                        fail("partial prefix mismatch; retained")
                    remaining -= amount
                with os.fdopen(os.dup(source), "rb") as src, os.fdopen(os.dup(blob), "ab") as dst:
                    shutil.copyfileobj(src, dst, 8 * 1024 * 1024)
        elif meta.st_size < item["size"]:
            # /proc/self/fd is the inherited actual inode, not a mutable parent path.
            run_download([
                "curl", "--fail", "--location", "--proto", "=https", "--proto-redir", "=https",
                "--connect-timeout", "30", "--speed-limit", "1024", "--speed-time", "120",
                "--retry", "3", "--retry-delay", "5", "--continue-at", "-",
                "--output", f"/proc/self/fd/{blob}", item["url"],
            ], (blob,))
        os.fsync(blob)
        if os.fstat(blob).st_size != item["size"] or hash_fd(blob, item["algorithm"]) != item["checksum"]:
            fail("download integrity failed; retained partial, never promoted")
        sha256 = hash_fd(blob)
        assert_live(root, rfd)
        if identity(os.stat(".downloads", dir_fd=rfd, follow_symlinks=False)) != identity(os.fstat(cfd)):
            fail("cache directory changed; retained transaction")
        stage_name = ".stage-" + name + "-" + uuid.uuid4().hex
        os.mkdir(stage_name, 0o700, dir_fd=rfd)
        print(f"sylph-db: staging={root / stage_name}; interruptions retain recovery evidence", file=sys.stderr)
        sfd = os.open(stage_name, DIR_FLAGS, dir_fd=rfd)
        stack.callback(os.close, sfd)
        filename = "database" + item["suffix"]
        # Move the verified inode into our exclusive stage. An interrupted stage
        # is retained as recovery evidence; no recursive cleanup ever runs.
        if identity(os.stat(blob_name, dir_fd=cfd, follow_symlinks=False)) != blob_inode:
            fail("partial changed before staging")
        os.rename(blob_name, filename, src_dir_fd=cfd, dst_dir_fd=sfd)
        # Reopen through the new name: some VM sharing implementations cache
        # attributes by pathname when chmod uses a pre-rename descriptor.
        staged_blob = os.open(filename, FILE_FLAGS, dir_fd=sfd)
        try:
            if identity(os.fstat(staged_blob)) != blob_inode:
                fail("staged database inode changed")
            os.fchmod(staged_blob, 0o644)
            os.fsync(staged_blob)
        finally:
            os.close(staged_blob)
        record = {
            "schema": 1, "id": name, "file": filename, "size": item["size"], "sha256": sha256,
            "source_identity": item["source_identity"], "source": item["source"],
            "source_integrity": {"algorithm": item["algorithm"], "checksum": item["checksum"]},
            "license_sha256": hashlib.sha256(item["notice"].encode()).hexdigest(),
            "prepared_with": VERSION,
            "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        write_at(sfd, "RESOURCE_LICENSE.txt", item["notice"].encode(), 0o644)
        raw = (json.dumps(record, indent=2) + "\n").encode()
        write_at(sfd, "manifest.json", raw, 0o644)
        write_at(sfd, "READY", (hashlib.sha256(raw).hexdigest() + "\n").encode(), 0o644)
        os.fchmod(sfd, 0o755)
        verify_fd(sfd, name)
        os.fsync(sfd)
        assert_live(root, rfd)
        if identity(os.stat(stage_name, dir_fd=rfd, follow_symlinks=False)) != identity(os.fstat(sfd)):
            fail("staging changed; retained transaction")
        rename_noreplace(rfd, stage_name, name)
        os.fsync(rfd)
        assert_live(root, rfd)
        unlink_owned(cfd, identity_name, identity_inode)
        print(f"installed: {root / name / filename}")
        return record


def recover(root, name, stage_name, checksum):
    """Promote only an explicitly selected, complete verified stage; never delete it."""
    name = identifier(name)
    if not re.fullmatch(r"\.stage-" + re.escape(name) + r"-[0-9a-f]{32}", stage_name):
        fail("--stage must be the matching transaction basename, not a path")
    if not re.fullmatch(r"[0-9a-f]{64}", checksum):
        fail("--sha256 must be the expected database SHA256")
    with locked_root(root) as rfd:
        records = verify_root_fd(rfd, False)
        if name in records:
            if records[name]["sha256"] != checksum:
                fail("existing destination differs; preserved")
            print(f"already complete: {Path(root) / name}; any old stage is retained")
            return records[name]
        sfd = os.open(stage_name, DIR_FLAGS, dir_fd=rfd)
        try:
            record = verify_fd(sfd, name)
            if record["sha256"] != checksum:
                fail("recovery checksum mismatch; stage retained")
            assert_live(root, rfd)
            if identity(os.stat(stage_name, dir_fd=rfd, follow_symlinks=False)) != identity(os.fstat(sfd)):
                fail("recovery staging changed; retained")
            rename_noreplace(rfd, stage_name, name)
            os.fsync(rfd)
            assert_live(root, rfd)
            print(f"recovered: {Path(root) / name / record['file']}")
            return record
        finally:
            os.close(sfd)


def rename_noreplace(fd, source, target):
    # Runtime platforms are native Linux; no non-atomic check/rename fallback.
    libc = ctypes.CDLL(None, use_errno=True)
    fn = libc.renameat2
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    if fn(fd, os.fsencode(source), fd, os.fsencode(target), 1):
        err = ctypes.get_errno()
        raise OSError(err, f"atomic promotion refused (old destination preserved): {target}")


def main():
    parser = argparse.ArgumentParser(
        description="Install one explicit immutable Sylph DB member; analysis never downloads.",
        epilog="Use a private/admin-controlled root (0755 or 0700). Downloads use a 0700 cache, "
        "resume with the same command, and never overwrite a completed member. "
        "No --force: damaged members must be quarantined by the administrator. "
        "Use actual backend binds for persistent installation and read-only reuse.",
    )
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="List the bundled fixed GTDB catalog without network access")
    child = sub.add_parser("verify-root", help="Fully verify every published member without writes")
    child.add_argument("--db-root", required=True, type=Path)
    child.add_argument("--quiet", action="store_true")
    child = sub.add_parser("recover", help="Promote an explicitly selected complete interrupted stage")
    child.add_argument("--db-root", required=True, type=Path)
    child.add_argument("--id", required=True)
    child.add_argument("--stage", required=True)
    child.add_argument("--sha256", required=True)
    for mode in ("install", "import", "fetch", "verify"):
        child = sub.add_parser(mode)
        child.add_argument("--id", required=True)
        child.add_argument("--db-root", required=True, type=Path)
        if mode != "verify":
            child.add_argument("--dry-run", action="store_true")
            if mode != "fetch":
                child.add_argument("--file", type=Path, required=(mode == "import"),
                                   help="Already acquired local member; no download")
        if mode in ("import", "fetch"):
            child.add_argument("--sha256", required=True)
            child.add_argument("--source", required=True)
            child.add_argument("--license-file", required=True, type=Path)
        if mode == "fetch":
            child.add_argument("--url", required=True, help="Public HTTPS URL; content fixed by SHA256")
            child.add_argument("--size", required=True, type=int)
            child.add_argument("--format", required=True, choices=("syldb", "syl2db"))
            child.add_argument("--rights-reviewed", action="store_true", required=True,
                               help="Confirm automatic acquisition and intended sharing are permitted")
    args = parser.parse_args()
    if args.command == "verify-root":
        records = verify_root(args.db_root)
        if not args.quiet:
            print(json.dumps(records, indent=2))
        return
    if args.command == "recover":
        recover(args.db_root, args.id, args.stage, args.sha256)
        return
    catalog = json.loads(CATALOG.read_text())
    if args.command == "list":
        print(json.dumps(catalog, indent=2))
        return
    name = identifier(args.id)
    if not args.db_root.is_absolute():
        fail("--db-root must be an absolute container-visible path")
    if args.command == "verify":
        records = verify_root(args.db_root)
        if name not in records:
            fail("selected member not found")
        print(json.dumps(records[name], indent=2))
        return
    if args.command == "install":
        if name not in catalog["members"]:
            fail("unknown fixed catalog member; use list, or import an authorized custom database")
        item = dict(catalog["members"][name], id=name)
    else:
        if name in catalog["members"]:
            fail("fixed catalog IDs must use install (optionally --file)")
        if not re.fullmatch("[0-9a-f]{64}", args.sha256):
            fail("--sha256 must be a lowercase SHA256")
        if args.command == "import":
            regular(args.file)
            if args.file.suffix not in (".syldb", ".syl2db"):
                fail("custom import accepts .syldb or .syl2db")
            with open_file(args.file) as source:
                size, suffix = os.fstat(source).st_size, args.file.suffix
        else:
            parsed = urlsplit(args.url)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
                fail("fetch requires public HTTPS without embedded credentials or fragments")
            if args.size <= 0:
                fail("--size must be a positive exact byte count")
            size, suffix = args.size, "." + args.format
        with open_file(args.license_file) as notice_fd:
            notice = os.read(notice_fd, 1024 * 1024 + 1).decode("utf-8")
        if not notice.strip() or len(notice) > 1024 * 1024:
            fail("resource license/permission notice must be nonempty and at most 1 MiB")
        if not args.source.strip() or "\n" in args.source:
            fail("provide a one-line stable source/provenance")
        item = {
            "id": name, "size": size,
            "suffix": suffix, "algorithm": "sha256", "checksum": args.sha256,
            "source": args.source, "notice": notice,
            "source_identity": json.dumps([args.source, args.sha256, size, suffix, hashlib.sha256(notice.encode()).hexdigest()]),
        }
        if item["size"] == 0:
            fail("empty custom database")
        if args.command == "fetch":
            item["url"] = args.url
            item["source_identity"] = json.dumps([item["source_identity"], args.url, size, suffix])
    local_file = getattr(args, "file", None)
    if args.dry_run:
        print(json.dumps(dict(item, destination=str(args.db_root / name),
                              reserve_bytes=RESERVE, network=local_file is None), indent=2))
        return
    install(args.db_root, item, local_file)


if __name__ == "__main__":
    def interrupted(signum, frame):
        print(f"sylph-db: interrupted signal={signum}; cache/staging retained; lock released on exit", file=sys.stderr)
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGINT, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    try:
        main()
    except (ValueError, OSError, KeyError, json.JSONDecodeError, subprocess.CalledProcessError) as error:
        print(f"sylph-db: stage=prepare-or-verify exit=1: {error}", file=sys.stderr)
        sys.exit(1)
