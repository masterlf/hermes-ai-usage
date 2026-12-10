"""Exercise the candidate archive on the runner, not the packaged Hermes app."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "ai-usage-monitor"
RUNTIME = (
    "plugin.yaml",
    "__init__.py",
    "dashboard/manifest.json",
    "dashboard/plugin_api.py",
    "dashboard/dist/index.js",
    "dashboard/dist/style.css",
    "desktop/plugin.js",
)
ARCHIVE_FILES = set(RUNTIME) | {
    "CHANGELOG.md",
    "LICENSE",
    "NOTICE",
    "README.md",
    "docs/INSTALLATION.md",
    "scripts/install_release.py",
}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def run(*args: str | Path, cwd: Path = ROOT) -> str:
    result = subprocess.run(  # noqa: S603 - fixed tools and arguments in an isolated CI fixture
        args,
        cwd=cwd,
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        timeout=60,
    )
    return result.stdout.strip()


def exact_source() -> tuple[str, str]:
    head = run("git", "rev-parse", "HEAD")
    expected = os.environ.get("CANDIDATE_SHA", "")
    require(re.fullmatch(r"[0-9a-f]{40}", expected) is not None, "set full CANDIDATE_SHA")
    require(head == expected, "checkout does not match the candidate commit")
    require(not run("git", "status", "--porcelain"), "candidate checkout must be clean")
    return head, run("git", "rev-parse", "HEAD^{tree}")


def check_archive(archive: Path, version: str) -> None:
    prefix = f"hermes-ai-usage-v{version}/"
    with tarfile.open(archive, "r:gz") as bundle:
        members = bundle.getmembers()
        require(
            sorted(member.name for member in members)
            == sorted(prefix + p for p in ARCHIVE_FILES),
            "archive member set differs from the hybrid package contract",
        )
        for member in members:
            path = member.name.removeprefix(prefix)
            mode = 0o755 if path == "scripts/install_release.py" else 0o644
            require(
                member.type == tarfile.REGTYPE
                and member.mode == mode
                and member.uid == member.gid == member.mtime == 0
                and member.uname == member.gname == "root",
                f"unexpected metadata for archive member {path}",
            )
            stream = bundle.extractfile(member)
            if stream is None:
                raise ValueError(f"missing bytes for {path}")
            with stream:
                require(
                    stream.read() == (ROOT / path).read_bytes(), f"wrong archive bytes: {path}"
                )
            blob = run("git", "hash-object", "--no-filters", path)
            require(blob == run("git", "rev-parse", f"HEAD:{path}"), f"wrong Git blob: {path}")


def check_manifests(package: Path, version: str) -> None:
    manifest = json.loads((package / "dashboard/manifest.json").read_text(encoding="utf-8"))
    require(
        manifest.get("name") == PLUGIN_ID and manifest.get("version") == version,
        "Dashboard manifest has the wrong identity",
    )
    require(manifest.get("tab", {}).get("path") == "/ai-usage", "unexpected Dashboard tab")
    for key, path in {
        "entry": "dist/index.js",
        "css": "dist/style.css",
        "api": "plugin_api.py",
    }.items():
        require(manifest.get(key) == path, f"unexpected Dashboard {key} path")
        require((package / "dashboard" / path).is_file(), f"missing Dashboard {key}")
    root = (package / "plugin.yaml").read_text(encoding="utf-8")
    for key, value in {
        "name": PLUGIN_ID,
        "version": version,
        "api_version": "1",
        "manifest_version": "1",
    }.items():
        fields = [line for line in root.splitlines() if line.startswith(f"{key}:")]
        require(fields == [f"{key}: {value}"], f"wrong root manifest field: {key}")


def check_lifecycle(package: Path, scratch: Path) -> None:
    fixture = scratch / "synthetic home with spaces"
    payload = fixture / "plugins" / PLUGIN_ID
    unrelated = fixture / "plugins/other-plugin/keep.txt"
    config = fixture / "config.yaml"
    outside = scratch / "outside.sentinel"
    unrelated.parent.mkdir(parents=True)
    expected = {config: b"plugins: {}\n", unrelated: b"preserve\n", outside: b"outside\n"}
    for path, data in expected.items():
        path.write_bytes(data)
    installer = package / "scripts/install_release.py"
    args = (
        sys.executable,
        "-B",
        installer,
        "--hermes-home",
        fixture,
        "--backup-id",
        "native-fixture",
    )
    # This exercises filesystem behavior only; this fixture is not a Hermes host.
    run(*args, "--host-contract", "unified-desktop-plugin-root-v1")
    files = {
        path.relative_to(payload).as_posix() for path in payload.rglob("*") if path.is_file()
    }
    require(files == set(RUNTIME), "installer did not place exactly one hybrid payload")
    require(not (fixture / "desktop-plugins" / PLUGIN_ID).exists(), "duplicate Desktop copy")
    for relative in RUNTIME:
        require(
            (payload / relative).read_bytes() == (package / relative).read_bytes(),
            f"installed bytes differ: {relative}",
        )
    require(
        all(path.read_bytes() == data for path, data in expected.items()),
        "install mutated sentinels",
    )
    run(*args, "--rollback")
    require(not payload.exists(), "fresh install rollback left its payload")
    after = {path for path in fixture.rglob("*") if path.is_file()}
    require(after == {config, unrelated}, "rollback left unexpected files in the home")
    require(
        all(path.read_bytes() == data for path, data in expected.items()),
        "rollback mutated sentinels",
    )


def main() -> None:
    head, tree = exact_source()
    tar = (
        Path(os.environ["SYSTEMROOT"]) / "System32/tar.exe"
        if os.name == "nt"
        else Path("/usr/bin/tar")
    )
    print(
        f"candidate={head} tree={tree} os={platform.system()} arch={platform.machine()}",
        flush=True,
    )
    node_version = run("node", "--version")
    tar_version = run(tar, "--version").splitlines()[0]
    print(f"python={platform.python_version()} node={node_version} tar={tar_version}", flush=True)
    with tempfile.TemporaryDirectory(prefix="ai-usage-contract-") as temporary:
        scratch = Path(temporary).resolve()
        for stage in ("first", "second"):
            run(
                sys.executable,
                "-B",
                ROOT / "scripts/build_release.py",
                "--output-dir",
                scratch / stage,
            )
        first = scratch / "first"
        archives = list(first.glob("hermes-ai-usage-v*.tar.gz"))
        require(len(archives) == 1, "expected one candidate archive")
        archive = archives[0]
        version = archive.name.removeprefix("hermes-ai-usage-v").removesuffix(".tar.gz")
        require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) is not None, "invalid version")
        checksum = (first / "SHA256SUMS").read_bytes()
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        require(checksum == f"{digest}  {archive.name}\n".encode("ascii"), "checksum mismatch")
        for path in (archive, first / "SHA256SUMS"):
            require(
                path.read_bytes() == (scratch / "second" / path.name).read_bytes(),
                f"non-deterministic build output: {path.name}",
            )
        check_archive(archive, version)
        extracted = scratch / "native extraction"
        extracted.mkdir()
        run(tar, "-xzf", archive, "-C", extracted)
        package = extracted / f"hermes-ai-usage-v{version}"
        for path in ARCHIVE_FILES:
            require(
                (package / path).read_bytes() == (ROOT / path).read_bytes(),
                f"native extraction: {path}",
            )
        check_manifests(package, version)
        for surface, bundle in (
            ("dashboard", "dashboard/dist/index.js"),
            ("desktop", "desktop/plugin.js"),
        ):
            run("node", "--check", package / bundle)
            print(
                run("node", ROOT / f"tests/test_{surface}_bundle.cjs", cwd=package), flush=True
            )
        for path in ("__init__.py", "dashboard/plugin_api.py"):
            shutil.copyfile(package / path, scratch / Path(path).name)
            run(sys.executable, "-m", "py_compile", scratch / Path(path).name)
        check_lifecycle(package, scratch)
        tar_digest = hashlib.sha256(gzip.decompress(archive.read_bytes())).hexdigest()
        print(
            f"plugin={PLUGIN_ID} version={version} archive_sha256={digest} tar_sha256={tar_digest}"
        )
        print("PASS: native archive/package fixture only; no packaged Desktop app was launched")


if __name__ == "__main__":
    main()
