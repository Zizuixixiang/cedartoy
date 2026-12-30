"""Build one pinned, externally owned release into a NEW private directory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import tarfile

REVIEW = "494ec02b701d977e3d10319dbd843dbbebb347f0"
APPROVED = "889bfb0009de94b5179d75806ca3ad9558a4f67d"
# market.sha256 from APPROVED, for candle-duel 2aca14c9862754c67303674bad40b7e8ef8fcc31.
MARKET_MANIFEST = "f6b680bc289079ab1653ac0da91663ca617df7802ef178dc7cca1b9dba473386"


def copy_market(market_dir, output):
    """Accept only the exact tree described by the exported, pinned manifest."""
    manifest = (output / "market.sha256").read_bytes()
    if hashlib.sha256(manifest).hexdigest() != MARKET_MANIFEST:
        raise SystemExit("Unexpected market manifest")
    expected = {}
    for line in manifest.decode("ascii").splitlines():
        digest, name = line.split("  ")
        path = Path(name).relative_to("data")
        if ".." in path.parts or path in expected:
            raise SystemExit("Invalid market path")
        expected[path] = digest
    if len(expected) != 100 or not stat.S_ISDIR(market_dir.lstat().st_mode):
        raise SystemExit("Expected an offline data directory with 100 market files")
    directories = {path.parent for path in expected} - {Path(".")}
    actual = set()
    for entry in market_dir.rglob("*"):
        path = entry.relative_to(market_dir)
        mode = entry.lstat().st_mode
        if path in directories:
            if not stat.S_ISDIR(mode):
                raise SystemExit("Invalid market subdirectory")
        elif not stat.S_ISREG(mode):
            raise SystemExit("Unexpected market file type")
        actual.add(path)
    if actual != expected.keys() | directories:
        raise SystemExit("Missing or unexpected market files")
    data = output / "data"
    data.mkdir(mode=0o700)
    for directory in directories:
        (data / directory).mkdir(mode=0o700)
    for path, digest in expected.items():
        # Write only bytes we hashed. Do not copy links, permissions or other files.
        with os.fdopen(os.open(market_dir / path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
            content = stream.read()
        if hashlib.sha256(content).hexdigest() != digest:
            raise SystemExit(f"Market checksum mismatch: {path}")
        (data / path).write_bytes(content)


def prepare(source, output, node, mode, market_dir=None):
    expected = {"review": REVIEW, "production": APPROVED}.get(mode)
    if not expected:
        raise SystemExit("Unapproved distribution")
    if (mode == "production") != (market_dir is not None):
        raise SystemExit("--market-dir is required for production and forbidden for review")
    if output.resolve().is_relative_to(source.resolve()) or (
            market_dir is not None and output.resolve().is_relative_to(market_dir.resolve())):
        raise SystemExit("Keep output outside source and market directories")
    if any(name != "lo" for _, name in socket.if_nameindex()):
        raise SystemExit("Build in an offline network namespace")
    if not os.path.isabs(node):
        raise SystemExit("Use an absolute Node.js executable")
    version = subprocess.check_output([node, "--version"], env={}, text=True)
    major, minor, _ = version.strip().lstrip("v").split(".")
    if major != "22" or int(minor) < 13:
        raise SystemExit("Expected Node.js 22.13+ (22.x)")
    git = ["git", "--no-replace-objects", "-C", str(source)]
    git_env = {"GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1"}
    if subprocess.check_output(git + ["rev-parse", "HEAD"], env=git_env, text=True).strip() != expected:
        raise SystemExit("Unreviewed upstream revision")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        # Export tracked files, never runtime data, local overrides or .git.
        with subprocess.Popen(git + ["archive", expected], env=git_env, stdout=subprocess.PIPE) as proc:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
                for entry in archive:
                    if not (entry.isdir() or entry.isfile()) or '..' in Path(entry.name).parts or entry.name.startswith('/'):
                        raise ValueError("Unexpected archive member")
                    archive.extract(entry, output)
            if proc.wait():
                raise SystemExit("Archive failed")
        if market_dir is not None:
            copy_market(market_dir, output)
        (output / "dist").mkdir()
        # Upstream market.mjs sees a complete data tree. No child process permission.
        subprocess.run([node, "--permission", "--allow-fs-read=" + str(output),
                        "--allow-fs-write=" + str(output / "dist"), "build.mjs"],
                       cwd=output, check=True, env={"HOME": str(output)})
        # Reuse the worker, never start the standalone password/diagnostics server.
        bundle = output / "dist/server/index.js"
        with bundle.open("a") as stream:
            stream.write("\nexport { PAGE, SETTLEMENT_ASSETS };\n")
            if mode == "production":
                stream.write("if (MARKETS.length !== 16 || EXPANDED_STOCKS.length !== 5403 || "
                             "COLLECTION_KEYS.size !== 79) throw Error('Incomplete production bundle');\n")
        meta = dict(mode=mode, commit=expected)
        if mode == "production":
            digest = hashlib.sha256()
            with bundle.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            meta["bundle_sha256"] = digest.hexdigest()
        (output / "cedar.json").write_text(json.dumps(meta))
    except BaseException:
        shutil.rmtree(output)
        raise


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--node", required=True)
    parser.add_argument("--mode", choices=("review", "production"), required=True)
    parser.add_argument("--market-dir", type=Path, help="Offline 2aca14c data directory (production only)")
    args = parser.parse_args()
    prepare(args.source.resolve(), args.output.absolute(), args.node, args.mode, args.market_dir)
