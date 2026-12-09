#!/usr/bin/python3
"""Offline synthetic storage regression; not production database validation."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

loader = importlib.machinery.SourceFileLoader("sylph_db", "/opt/sylph/bin/sylph-db")
spec = importlib.util.spec_from_loader(loader.name, loader)
db = importlib.util.module_from_spec(spec)
loader.exec_module(db)
base = Path(sys.argv[1]).resolve()
root = base / "db"
root.mkdir(mode=0o755)
source = base / "fixture.syldb"
source.write_bytes(b"synthetic storage-contract member\n" * 17)
checksum = db.digest(source)
item = dict(id="synthetic-v1", size=source.stat().st_size, suffix=".syldb",
            source="urn:taffish:synthetic", source_identity=checksum,
            notice="Synthetic test content, CC0-1.0.\n", algorithm="sha256",
            checksum=checksum, url="https://example.invalid/synthetic")
checks = 0


def check(condition):
    global checks
    assert condition
    checks += 1


def rejects(function):
    global checks
    try:
        function()
    except (ValueError, OSError):
        checks += 1
        return
    raise AssertionError("invalid state accepted")


record = db.install(root, item, source)
check(db.verify_root(root)[item["id"]] == record)
before = (root / item["id"] / "manifest.json").read_bytes()
db.install(root, item, source)
check((root / item["id"] / "manifest.json").read_bytes() == before)
check((root / item["id"]).stat().st_mode & 0o777 == 0o755)
check((root / ".downloads").stat().st_mode & 0o777 == 0o700)
rejects(lambda: db.install(root, dict(item, source_identity="changed"), source))
rejects(lambda: db.identifier("../escape"))

# Whole-root validation must also apply to idempotence and a new member.
broken = root / "partial-v1"
broken.mkdir()
for call in (lambda: db.verify_root(root), lambda: db.install(root, item, source),
             lambda: db.install(root, dict(item, id="new-v1"), source)):
    rejects(call)
check(not (root / "new-v1").exists())
broken.rmdir()
link = root / "link-v1"
link.symlink_to(root / item["id"], target_is_directory=True)
rejects(lambda: db.verify_root(root))
rejects(lambda: db.install(root, dict(item, id="new-v1"), source))
link.unlink()

# Never recursively remove old staging or follow links to outside files.
stage_old = root / (".stage-old-" + "a" * 32)
stage_old.mkdir(mode=0o700)
(stage_old / "sentinel").write_text("preserve")
db.install(root, dict(item, id="new-v1"), source)
check((stage_old / "sentinel").read_text() == "preserve")
outside = base / "outside"
outside.mkdir()
(outside / "sentinel").write_text("outside")
stage_link = root / (".stage-linked-" + "b" * 32)
stage_link.symlink_to(outside, target_is_directory=True)
rejects(lambda: db.install(root, item, source))
check((outside / "sentinel").read_text() == "outside")
stage_link.unlink()

member = root / item["id"]
data = member / "database.syldb"
original = data.read_bytes()
data.chmod(0o666)
rejects(lambda: db.verify_root(root))
data.chmod(0o644)
data.write_bytes(b"X" * len(original))
rejects(lambda: db.install(root, dict(item, id="blocked-v1"), source))
check(not (root / "blocked-v1").exists())
data.write_bytes(original)
check(db.verify_root(root)[item["id"]] == record)
(member / "unexpected").touch()
rejects(lambda: db.verify_root(root))
(member / "unexpected").unlink()
ready = member / "READY"
old_ready = ready.read_bytes()
ready.write_text("0" * 64 + "\n")
rejects(lambda: db.verify_root(root))
ready.write_bytes(old_ready)
root.chmod(0o777)
rejects(lambda: db.verify_root(root))
root.chmod(0o755)
badsha = dict(item, id="badsha-v1", checksum="0" * 64)
rejects(lambda: db.install(root, badsha, source))
check(not (root / "badsha-v1").exists())
check((root / ".downloads/badsha-v1.part").exists())

# Kernel locks release even after an uncatchable termination; no stale PID file.
with db.locked_root(root):
    rejects(lambda: db.install(root, dict(item, id="locked-v1"), source))
check(db.install(root, item, source) == record)
child = subprocess.Popen([sys.executable, "-c",
    "import fcntl,sys; f=open(sys.argv[1], 'r+'); fcntl.flock(f,fcntl.LOCK_EX); print('locked',flush=True); sys.stdin.read()",
    str(root / ".sylph.lock")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
try:
    check(child.stdout.readline().strip() == "locked")
    rejects(lambda: db.install(root, item, source))
    child.kill(); child.wait(timeout=10)
    check(db.install(root, item, source) == record)
finally:
    if child.poll() is None:
        child.kill(); child.wait(timeout=10)
    child.stdin.close(); child.stdout.close()

# Interrupted transport preserves cached bytes and the original failure code.
real_transport = db.run_download
calls = []
def transport(argv, pass_fds=()):
    calls.append(argv)
    fd = pass_fds[0]
    if len(calls) == 1:
        os.write(fd, original[:10])
        raise SystemExit(56)
    os.lseek(fd, 0, 0)
    check(os.read(fd, 10) == original[:10])
    os.write(fd, original[10:])
db.run_download = transport
try:
    db.install(root, dict(item, id="resume-v1"))
except SystemExit as error:
    check(error.code == 56)
else:
    raise AssertionError("expected transport failure")
check(not (root / "resume-v1").exists())
db.install(root, dict(item, id="resume-v1"))
check(db.verify_root(root)["resume-v1"]["sha256"] == checksum)
check(len(calls) == 2 and calls[1][calls[1].index("--continue-at") + 1] == "-")
check(calls[1][calls[1].index("--proto") + 1] == "=https")
db.run_download = real_transport

# Complete interrupted stage recovery, wrong hash rejection and idempotence.
promote = db.rename_noreplace
def stop_before_promote(*args):
    raise SystemExit(143)
db.rename_noreplace = stop_before_promote
try:
    db.install(root, dict(item, id="recover-v1"), source)
except SystemExit as error:
    check(error.code == 143)
finally:
    db.rename_noreplace = promote
stages = list(root.glob(".stage-recover-v1-*"))
check(len(stages) == 1 and not (root / "recover-v1").exists())
rejects(lambda: db.recover(root, "recover-v1", stages[0].name, "0" * 64))
db.recover(root, "recover-v1", stages[0].name, checksum)
db.recover(root, "recover-v1", stages[0].name, checksum)
check(db.install(root, dict(item, id="recover-v1"), source)["sha256"] == checksum)
check((stage_old / "sentinel").read_text() == "preserve")

# Parent path substitution fails without moving/deleting the outside sentinel.
parent = base / "parent"
parent.mkdir()
race_root = parent / "root"
race_root.mkdir(mode=0o755)
outside_root = outside / "root"
outside_root.mkdir()
(outside_root / "sentinel").write_text("untouched")
def swap_at_promote(fd, stage, target):
    parent.rename(base / "parent-saved")
    parent.symlink_to(outside, target_is_directory=True)
    db.assert_live(race_root, fd)
db.rename_noreplace = swap_at_promote
rejects(lambda: db.install(race_root, dict(item, id="race-v1"), source))
db.rename_noreplace = promote
check((outside_root / "sentinel").read_text() == "untouched")
check(len(list((base / "parent-saved/root").glob(".stage-race-v1-*"))) == 1)
parent.unlink()
(base / "parent-saved").rename(parent)
db.recover(race_root, "race-v1", next(race_root.glob(".stage-race-v1-*")).name, checksum)

catalog = json.loads(db.CATALOG.read_text())
check(len(catalog["members"]) == 6)
for name, entry in catalog["members"].items():
    check("generation=" in entry["url"] and entry["algorithm"] == "md5" and entry["size"] > 0)
notice = base / "LICENSE"
notice.write_text("Synthetic engineering fixture, CC0-1.0.\n")
fetch = [sys.executable, "/opt/sylph/bin/sylph-db", "fetch", "--id", "custom-https-v1", "--db-root", str(root),
         "--sha256", checksum, "--source", "urn:taffish:synthetic", "--license-file", str(notice),
         "--url", "https://example.invalid/fixed.syldb", "--size", str(source.stat().st_size),
         "--format", "syldb", "--rights-reviewed", "--dry-run"]
plan = subprocess.run(fetch, check=True, capture_output=True, text=True)
check(json.loads(plan.stdout)["checksum"] == checksum)
check(not (root / "custom-https-v1").exists())
for flag, value in [("--url", "http://example.invalid/fixed.syldb"),
                    ("--url", "https://user:password@example.invalid/fixed.syldb"),
                    ("--size", "0"), ("--sha256", "bad")]:
    invalid = fetch.copy(); invalid[invalid.index(flag) + 1] = value
    result = subprocess.run(invalid, capture_output=True, text=True)
    check(result.returncode != 0 and "stage=prepare-or-verify" in result.stderr)
invalid = fetch.copy(); invalid.remove("--rights-reviewed")
check(subprocess.run(invalid, capture_output=True).returncode != 0)
print(f"sylph-db storage contract: {checks} PASS")
