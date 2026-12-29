"""Build one pinned, externally owned release into a NEW private directory."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import tarfile

REVIEW = "494ec02b701d977e3d10319dbd843dbbebb347f0"
# Only populate after reviewing the actual production distribution and licenses.
APPROVED = None


def prepare(source, output, node, mode):
    expected = REVIEW if mode == "review" else APPROVED
    if not expected:
        raise SystemExit("No approved production distribution")
    if any(name != "lo" for _, name in socket.if_nameindex()):
        raise SystemExit("Build in an offline network namespace")
    if not os.path.isabs(node):
        raise SystemExit("Use an absolute Node.js executable")
    version = subprocess.check_output([node, "--version"], env={}, text=True)
    major, minor, _ = version.strip().lstrip("v").split(".")
    if major != "22" or int(minor) < 13:
        raise SystemExit("Expected Node.js 22.13+ (22.x)")
    git = ["git", "-C", str(source)]
    if subprocess.check_output(git + ["rev-parse", "HEAD"], text=True).strip() != expected:
        raise SystemExit("Unreviewed upstream revision")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    # Export tracked files, never runtime data, local overrides or .git.
    with subprocess.Popen(git + ["archive", expected], stdout=subprocess.PIPE) as proc:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
            for entry in archive:
                if not (entry.isdir() or entry.isfile()) or '..' in Path(entry.name).parts or entry.name.startswith('/'):
                    raise ValueError("Unexpected archive member")
                archive.extract(entry, output)
        if proc.wait():
            raise SystemExit("Archive failed")
    (output / "dist").mkdir()
    subprocess.run([node, "--permission", "--allow-fs-read=" + str(output),
                    "--allow-fs-write=" + str(output / "dist"), "build.mjs"],
                   cwd=output, check=True, env={"HOME": str(output)})
    # Reuse the worker, never start the standalone password/diagnostics server.
    bundle = output / "dist/server/index.js"
    with bundle.open("a") as stream:
        stream.write("\nexport { PAGE, SETTLEMENT_ASSETS };\n")
    (output / "cedar.json").write_text(json.dumps(dict(mode=mode, commit=expected)))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--node", required=True)
    parser.add_argument("--mode", choices=("review", "production"), required=True)
    args = parser.parse_args()
    prepare(args.source.resolve(), args.output.resolve(), args.node, args.mode)
