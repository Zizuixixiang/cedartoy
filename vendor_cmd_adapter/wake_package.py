"""Load the reviewed release without running its self-extracting bootstrap."""
import ast
import base64
import hashlib
import io
from pathlib import Path
import stat
import tempfile
import threading
import zipfile

from .base import ROOT_DIR, VendorCmdError

SOURCE = ROOT_DIR / "vendor/wake/cw_bootstrap.py"
DIGEST = "472e3e9b98ed54bdc16ef1e957a8e74a288abe98587fe4618d0a01f9b7160703"
_lock = threading.Lock()
_cache = None


def engine_dir():
    global _cache
    with _lock:
        if _cache is not None:
            return _cache.name
        try:
            source = SOURCE.read_bytes()
        except OSError:
            raise VendorCmdError("Wake 托管包暂不可用，请联系管理员") from None
        if hashlib.sha256(source).hexdigest() != DIGEST:
            raise VendorCmdError("Wake 引导包版本变动，请重新审阅后启用")
        payload, = [ast.literal_eval(node.value) for node in ast.parse(source).body
                    if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id == "PAYLOAD"]
        tmp = tempfile.TemporaryDirectory(prefix="cedartoy-wake-")
        try:
            with zipfile.ZipFile(io.BytesIO(base64.b64decode(payload, validate=True))) as archive:
                for info in archive.infolist():
                    path = Path(info.filename)
                    if (path.is_absolute() or ".." in path.parts or "\\" in info.filename
                            or stat.S_ISLNK(info.external_attr >> 16)
                            or not (len(path.parts) == 1 and path.suffix in {".py", ".md"}
                                    or path.parent == Path("data") and path.suffix == ".json")):
                        raise VendorCmdError("Wake 引导包文件路径无效")
                    target = Path(tmp.name) / path
                    target.parent.mkdir(exist_ok=True)
                    with target.open("xb") as out:
                        out.write(archive.read(info))
        except BaseException:
            tmp.cleanup()
            raise
        _cache = tmp
        return tmp.name
