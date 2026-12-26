"""Configuration, constants, secure atomic I/O, and path redaction."""

import base64
import json
import tempfile
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict

CAS_BASE_URL = "https://pass.ujs.edu.cn/cas"
CAS_LOGIN_URL = f"{CAS_BASE_URL}/login"
CAS_QR_GET_URL = f"{CAS_BASE_URL}/qrCode/get"
CAS_QR_CODE_URL = f"{CAS_BASE_URL}/qrCode/code"
CAS_QR_STATUS_URL = f"{CAS_BASE_URL}/qrCode/status"

EHALL_BASE_URL = "http://ehall.ujs.edu.cn"
EHALL_LOGIN_URL = f"{EHALL_BASE_URL}/login"
EHALL_INDEX_URL = f"{EHALL_BASE_URL}/new/index.html"

WEBVPN_BASE_URL = "https://webvpn.ujs.edu.cn"
WEBVPN_LOGIN_URL = f"{WEBVPN_BASE_URL}/login"
WEBVPN_CAS_LOGIN_URL = f"{WEBVPN_BASE_URL}/login?cas_login=true"


JWXT_BASE_URL = "http://jwxt.ujs.edu.cn"
JWXT_SSO_URL = f"{JWXT_BASE_URL}/sso/jziotlogin"
JWXT_SCHEDULE_INDEX_URL = f"{JWXT_BASE_URL}/kbcx/xskbcxZccx_cxXskbcxIndex.html?gnmkdm=N2154&layout=default"
JWXT_SCHEDULE_API_URL = f"{JWXT_BASE_URL}/kbcx/xskbcxMobile_cxXsKb.html?gnmkdm=N2154"
JWXT_PERIOD_TIME_URL = f"{JWXT_BASE_URL}/jzgl/skxxMobile_cxRsdjc.html?gnmkdm=N2154"
JWXT_GRADES_INDEX_URL = f"{JWXT_BASE_URL}/cjcx/cjcx_cxDgXscj.html?gnmkdm=N305005&layout=default"
JWXT_GRADES_API_URL = f"{JWXT_BASE_URL}/cjcx/cjcx_cxDgXscj.html?doType=query&gnmkdm=N305005"
JWXT_EXAMS_INDEX_URL = f"{JWXT_BASE_URL}/kwgl/kscx_cxXsksxxIndex.html?gnmkdm=N358105&layout=default"
JWXT_EXAMS_API_URL = f"{JWXT_BASE_URL}/kwgl/kscx_cxXsksxxIndex.html?doType=query&gnmkdm=N358105"
JWXT_CREDITS_INDEX_URL = f"{JWXT_BASE_URL}/xsxy/xsxyqk_cxXsxyqkIndex.html?gnmkdm=N105515&layout=default"

YKT_BASE_URL = "https://ykt.ujs.edu.cn"
YKT_CAS_LOGIN_URL = f"{YKT_BASE_URL}/berserker-auth/cas/login/wisedu?targetUrl=https://ykt.ujs.edu.cn/plat-pc/?name=loginTransit"
YKT_CARDS_URL = f"{YKT_BASE_URL}/berserker-app/ykt/tsm/getCampusCards"
YKT_TURNOVER_URL = f"{YKT_BASE_URL}/berserker-search/search/personal/turnover"
YKT_TURNOVER_COUNT_URL = f"{YKT_BASE_URL}/berserker-search/statistics/turnover/count"

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

MIN_DOMAIN_INTERVAL_SEC = 0.2
DEFAULT_REQUEST_TIMEOUT_SEC = 15.0
CB_FAILURE_THRESHOLD = 3
CB_COOLDOWN_SEC = 1800

VALID_WEBVPN_MODES = ("auto", "always", "off")


def _default_home_dir() -> Path:
    env_home = os.environ.get("UJS_MCP_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser()
    return Path.home() / ".ujs-mcp"


def _default_min_interval() -> float:
    raw = os.environ.get("UJS_MCP_MIN_INTERVAL", "").strip()
    if not raw:
        return MIN_DOMAIN_INTERVAL_SEC
    try:
        value = float(raw)
    except ValueError:
        return MIN_DOMAIN_INTERVAL_SEC
    return max(MIN_DOMAIN_INTERVAL_SEC, value)


def _default_webvpn_mode() -> str:
    raw = os.environ.get("UJS_MCP_WEBVPN", "auto").strip().lower()
    if raw in VALID_WEBVPN_MODES:
        return raw
    return "auto"


@dataclass
class UjsConfig:
    """Runtime configuration for ujs-mcp."""

    home_dir: Path = field(default_factory=_default_home_dir)
    min_domain_interval: float = field(default_factory=_default_min_interval)
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT_SEC
    webvpn_mode: str = field(default_factory=_default_webvpn_mode)
    user_agent: str = DEFAULT_USER_AGENT
    cb_failure_threshold: int = CB_FAILURE_THRESHOLD
    cb_cooldown_sec: int = CB_COOLDOWN_SEC

    def __post_init__(self) -> None:
        self.home_dir = Path(self.home_dir)
        if self.min_domain_interval < MIN_DOMAIN_INTERVAL_SEC:
            self.min_domain_interval = MIN_DOMAIN_INTERVAL_SEC
        if self.webvpn_mode not in VALID_WEBVPN_MODES:
            self.webvpn_mode = "auto"

    @property
    def session_file(self) -> Path:
        return self.home_dir / "session.json"

    @property
    def circuit_breaker_file(self) -> Path:
        return self.home_dir / "circuit_breaker.json"


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        path.chmod(0o700)
    return path


def atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    ensure_private_dir(path.parent)
    fh = tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=path.name + ".", suffix=".tmp",
        mode="w", encoding="utf-8", delete=False,
    )
    tmp = Path(fh.name)
    try:
        with fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _dpapi(data: bytes, *, decrypt: bool) -> bytes:
    """Use current-user Windows DPAPI without interactive prompts."""
    import ctypes as ct

    class Blob(ct.Structure):
        _fields_ = [("size", ct.c_uint32), ("data", ct.c_void_p)]

    buffer = ct.create_string_buffer(data)
    source = Blob(len(data), ct.addressof(buffer))
    result = Blob()
    api = ct.windll.crypt32
    transform = api.CryptUnprotectData if decrypt else api.CryptProtectData
    if not transform(ct.byref(source), None, None, None, None, 1, ct.byref(result)):
        raise ct.WinError()
    try:
        return ct.string_at(result.data, result.size)
    finally:
        ct.windll.kernel32.LocalFree(ct.c_void_p(result.data))


def save_session(path: Path, data: Dict[str, Any]) -> None:
    if os.name == "nt":
        protected = _dpapi(json.dumps(data).encode("utf-8"), decrypt=False)
        data = {"dpapi": base64.b64encode(protected).decode("ascii")}
    atomic_write_json(path, data)


def load_session(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and "dpapi" in data:
        if os.name != "nt":
            raise ValueError("Windows session requires Windows DPAPI")
        data = json.loads(_dpapi(base64.b64decode(data["dpapi"], validate=True), decrypt=True))
    if not isinstance(data, dict) or not isinstance(data.get("cookies"), list):
        raise ValueError("Invalid session")
    return data


def read_json_file(path: Path) -> Dict[str, Any]:
    """Read a JSON object from disk, returning empty dict if absent or corrupt."""
    if not path.is_file():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            loaded = json.load(fh)
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def redact_path(path: Path) -> str:
    """Redact local user home / absolute paths before returning to MCP clients."""
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    try:
        home = Path.home().resolve()
        rel = resolved.relative_to(home)
        return "~/" + rel.as_posix()
    except (OSError, ValueError):
        return resolved.name or "<redacted>"
