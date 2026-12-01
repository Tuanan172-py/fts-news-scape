"""Quản lý và tải cấu hình hệ thống, nguồn tin, danh sách theo dõi và thông tin bảo mật."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def to_project_relative(path: str | Path) -> str:
    """Chuyển đổi đường dẫn tuyệt đối thành đường dẫn tương đối so với thư mục gốc dự án.

    Args:
        path: Đường dẫn tệp hoặc thư mục cần chuyển đổi.

    Returns:
        Chuỗi đường dẫn tương đối hoặc chuỗi đường dẫn gốc nếu nằm ngoài dự án.
    """
    p = Path(path)
    try:
        return p.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(path)


def resolve_project_path(path: str | Path) -> Path:
    """Chuyển đổi đường dẫn tương đối thành đường dẫn tuyệt đối dựa trên thư mục gốc dự án.

    Args:
        path: Đường dẫn tệp hoặc thư mục dạng chuỗi hoặc Path.

    Returns:
        Đối tượng Path tuyệt đối.
    """
    p = Path(path)
    return p if p.is_absolute() else (PROJECT_ROOT / p)
CONFIG_DIR = PROJECT_ROOT / "config"
DOMAINS_DIR = CONFIG_DIR / "domains"


def resolve_data_dir(data_dir: Path | str | None = None) -> Path:
    """Phân giải thư mục dữ liệu gốc từ tham số, biến môi trường hoặc thư mục dự án.

    Args:
        data_dir: Đường dẫn thư mục dữ liệu chỉ định tường minh (tùy chọn).

    Returns:
        Đường dẫn tuyệt đối tới thư mục dữ liệu.
    """
    if data_dir is not None and str(data_dir).strip() != "":
        return Path(str(data_dir).strip()).resolve()
    env_dir = (os.getenv("MONOCLE_DATA_DIR") or "").strip()
    return Path(env_dir).resolve() if env_dir else (PROJECT_ROOT / "data")


def _strip_data_prefix(rel_path: Path | str) -> Path:
    """Loại bỏ tiền tố `data/` ở đầu đường dẫn tương đối nếu có."""
    p = Path(rel_path)
    if p.parts and p.parts[0].lower() == "data":
        return Path(*p.parts[1:]) if len(p.parts) > 1 else Path(".")
    return p


def resolve_data_path(rel_path: Path | str, data_dir: Path | str | None = None) -> Path:
    """Phân giải đường dẫn tệp/thư mục vận hành tương đối so với thư mục dữ liệu gốc.

    Args:
        rel_path: Đường dẫn tương đối (có thể mang tiền tố `data/`) hoặc tuyệt đối.
        data_dir: Thư mục dữ liệu gốc ghi đè (tùy chọn).

    Returns:
        Đường dẫn tuyệt đối trong vùng dữ liệu vận hành.
    """
    p = Path(rel_path)
    if p.is_absolute():
        return p
    stripped = _strip_data_prefix(p)
    base = resolve_data_dir(data_dir)
    return base if stripped == Path(".") else (base / stripped)


def resolve_asset(rel_path: Path | str, data_dir: Path | str | None = None) -> Path:
    """Phân giải tài nguyên tĩnh hai tầng: thư mục dữ liệu vận hành trước, kho mã sau.

    Args:
        rel_path: Đường dẫn tương đối tới tài nguyên (có thể mang tiền tố `data/`) hoặc tuyệt đối.
        data_dir: Thư mục dữ liệu gốc ghi đè (tùy chọn).

    Returns:
        Đường dẫn tồn tại ở tầng ưu tiên, hoặc đường dẫn chuẩn trong thư mục dữ liệu gốc.
    """
    p = Path(rel_path)
    if p.is_absolute():
        return p
    stripped = _strip_data_prefix(p)
    base = resolve_data_dir(data_dir)
    primary = base if stripped == Path(".") else (base / stripped)
    if primary.exists():
        return primary
    repo_base = PROJECT_ROOT / "data"
    repo_asset = repo_base if stripped == Path(".") else (repo_base / stripped)
    if repo_asset.exists():
        return repo_asset
    return primary


DATA_DIR = resolve_data_dir()
LOGS_DIR = PROJECT_ROOT / "logs"
REPO_ROOT = PROJECT_ROOT.parent


def resolve_harness_db(
    explicit: Path | str | None = None,
    *,
    data_dir: Path | str | None = None,
) -> Path:
    """Phân giải đường dẫn tới `harness.db` theo thứ tự ưu tiên chuẩn.

    Thứ tự ưu tiên: `explicit` -> `data_dir/harness.db` -> `MONOCLE_HARNESS_DB` ->
    `HARNESS_DB_PATH` -> `MONOCLE_DATA_DIR/harness.db` -> `REPO_ROOT/harness.db`.

    Args:
        explicit: Đường dẫn hoặc `:memory:` chỉ định trực tiếp từ CLI/caller.
        data_dir: Thư mục dữ liệu gốc chỉ định tường minh (tùy chọn).

    Returns:
        Đường dẫn tuyệt đối tới `harness.db` hoặc `Path(":memory:")`.
    """
    if explicit is not None:
        raw_explicit = str(explicit).strip()
        if raw_explicit == ":memory:":
            return Path(":memory:")
        if raw_explicit:
            return Path(raw_explicit).resolve()

    if data_dir is not None and str(data_dir).strip() != "":
        return Path(str(data_dir).strip()).resolve() / "harness.db"

    env_hdb = (
        (os.getenv("MONOCLE_HARNESS_DB") or "").strip()
        or (os.getenv("HARNESS_DB_PATH") or "").strip()
    )
    if env_hdb:
        if env_hdb == ":memory:":
            return Path(":memory:")
        return Path(env_hdb).resolve()

    env_data = (os.getenv("MONOCLE_DATA_DIR") or "").strip()
    if env_data:
        return Path(env_data).resolve() / "harness.db"

    return REPO_ROOT / "harness.db"


@dataclass(frozen=True)
class DataPaths:
    """Tập đường dẫn dữ liệu và tài nguyên phân giải động cho một gốc dữ liệu.

    Attributes:
        root: Thư mục dữ liệu gốc hiện hành.
        db: Đường dẫn tới cơ sở dữ liệu `monocle.db`.
        entities_json: Đường dẫn tới danh mục thực thể `entities.json`.
        taxonomy_json: Đường dẫn tới phân loại thực thể `taxonomy.json`.
        prefix_dir: Thư mục chứa system prompt prefix của Article Lane.
        raw_html: Thư mục lưu HTML thô (Bronze).
        silver: Thư mục lưu dữ liệu văn bản đã làm sạch (Silver).
        work_packages: Thư mục gói công việc trung gian.
        article_tasks: Thư mục gói tác vụ đầu vào cho Article Lane.
        article_outputs: Thư mục đầu ra JSON của Article Lane.
        l1_outputs: Thư mục đầu ra L1.
        gold_outputs: Thư mục đầu ra Gold.
        mentions: Thư mục ghi nhận thực thể ngoài danh mục (`article_mentions`).
        proposals: Thư mục chứa đề xuất mở rộng danh mục thực thể.
        state: Thư mục trạng thái bàn giao (`HANDOFF-latest.md`).
        harness_db: Đường dẫn tới `harness.db`.
        users_output: Thư mục xuất báo cáo Excel cho người dùng.
    """

    root: Path
    db: Path
    entities_json: Path
    taxonomy_json: Path
    prefix_dir: Path
    raw_html: Path
    silver: Path
    work_packages: Path
    article_tasks: Path
    article_outputs: Path
    l1_outputs: Path
    gold_outputs: Path
    mentions: Path
    proposals: Path
    state: Path
    harness_db: Path
    users_output: Path
    ops_db: Path
    ops_dbos_db: Path
    lexicon_dir: Path
    agent_tasks: Path
    l1_tasks: Path
    agent_outputs: Path
    agent_bench: Path
    exports: Path
    conformance: Path
    staging: Path
    reports: Path
    logs: Path


def get_data_paths(data_dir: Path | str | None = None) -> DataPaths:
    """Dựng `DataPaths` động tại thời điểm gọi theo biến môi trường hiện hành.

    Args:
        data_dir: Thư mục dữ liệu gốc ghi đè (tùy chọn).

    Returns:
        Đối tượng `DataPaths` chứa toàn bộ đường dẫn chuẩn hóa.
    """
    has_explicit_dir = data_dir is not None and str(data_dir).strip() != ""
    root = resolve_data_dir(data_dir)
    env_data = (os.getenv("MONOCLE_DATA_DIR") or "").strip()
    env_db = (os.getenv("MONOCLE_DB_PATH") or "").strip()

    if has_explicit_dir:
        db = root / "monocle.db"
    elif env_db:
        db = Path(env_db).resolve()
    elif env_data:
        db = root / "monocle.db"
    else:
        db = resolve_db_path()

    if has_explicit_dir or env_data:
        uo = root / "users" / "output"
        legacy_uo = root / "users_output"
        users_output = uo if (uo.exists() or not legacy_uo.exists()) else legacy_uo
    else:
        users_output = REPO_ROOT / "users" / "output"

    return DataPaths(
        root=root,
        db=db,
        entities_json=resolve_asset("entities/entities.json", data_dir=data_dir),
        taxonomy_json=resolve_asset("entities/taxonomy.json", data_dir=data_dir),
        prefix_dir=resolve_asset("prefix", data_dir=data_dir),
        raw_html=root / "raw_html",
        silver=root / "silver",
        work_packages=root / "work_packages",
        article_tasks=root / "agent_tasks" / "article",
        article_outputs=root / "agent_outputs_article",
        l1_outputs=root / "agent_outputs_l1",
        gold_outputs=root / "agent_outputs",
        mentions=root / "article_mentions",
        proposals=root / "proposals",
        state=root / "state",
        harness_db=resolve_harness_db(data_dir=data_dir),
        users_output=users_output,
        ops_db=root / "ops.db",
        ops_dbos_db=root / "ops_dbos.db",
        lexicon_dir=resolve_asset("lexicon", data_dir=data_dir),
        agent_tasks=root / "agent_tasks",
        l1_tasks=root / "agent_tasks" / "l1",
        agent_outputs=root / "agent_outputs",
        agent_bench=root / "agent_bench",
        exports=root / "exports",
        conformance=resolve_asset("conformance", data_dir=data_dir),
        staging=root / "staging",
        reports=root / "reports",
        logs=root / "logs",
    )

OPERATIONAL_DB_PATH = Path("C:/data/news-scape/monocle.db")
ALLOW_SYNCED_DB_ENV = "MONOCLE_ALLOW_SYNCED_DB"

_DEFAULT_SETTINGS = {
    "database": {"path": str(OPERATIONAL_DB_PATH)},
    "logging": {"level": "INFO", "dir": str(LOGS_DIR)},
    "scheduler": {"interval_minutes": 15},
    "http": {"rate_limit": 3.0, "timeout": 30, "max_retries": 3},
    "morninger": {
        "capture_interval_minutes": 15,
        "rederive_interval_minutes": 30,
        "drift_hour": 6,
        "drift_minute": 0,
        "drift_limit": 100,
    },
}


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_settings() -> dict:
    """Tải cấu hình hệ thống từ settings.yaml kết hợp giá trị mặc định và biến môi trường.

    Returns:
        Dictionary chứa toàn bộ cấu hình hoạt động của hệ thống.
    """
    cfg = _deep_merge(_DEFAULT_SETTINGS, _load_yaml(CONFIG_DIR / "settings.yaml"))

    env_data_dir = (os.getenv("MONOCLE_DATA_DIR") or "").strip()
    env_db_path = (os.getenv("MONOCLE_DB_PATH") or "").strip()
    if env_db_path:
        cfg.setdefault("database", {})["path"] = env_db_path
    elif env_data_dir:
        cfg.setdefault("database", {})["path"] = str(Path(env_data_dir) / "monocle.db")

    cfg.setdefault("database", {})["path"] = str(resolve_db_path(cfg))
    return cfg


class UnsafeDatabasePathError(RuntimeError):
    """Báo đường dẫn DB vận hành rơi vào thư mục đồng bộ đám mây hoặc kho mã."""


def is_synced_location(path: Path) -> bool:
    """Cho biết đường dẫn có nằm trong OneDrive hoặc trong cây thư mục kho mã.

    SQLite ở chế độ WAL giữ ba tệp (`.db`, `-wal`, `-shm`). OneDrive đồng bộ chúng lệch
    nhịp nên sinh bản xung đột theo từng máy, và một tiến trình thiếu biến môi trường
    sẽ ghi vào bản sao cũ thay cho DB vận hành.

    Args:
        path: Đường dẫn tuyệt đối cần kiểm.

    Returns:
        True khi đường dẫn thuộc vùng đồng bộ hoặc thuộc kho mã.
    """
    if any(part.lower().startswith("onedrive") for part in path.parts):
        return True
    try:
        path.relative_to(REPO_ROOT.resolve())
        return True
    except ValueError:
        return False


def resolve_db_path(settings: dict | None = None) -> Path:
    """Phân giải đường dẫn tuyệt đối của DB vận hành và chặn vị trí không an toàn.

    Thứ tự ưu tiên: `MONOCLE_DB_PATH`, rồi `MONOCLE_DATA_DIR`, rồi `database.path` trong
    `settings.yaml`. Đường dẫn tương đối tính từ thư mục `project/`, không theo cwd.

    Args:
        settings: Cấu hình đã tải; None thì tự tải.

    Returns:
        Đường dẫn tuyệt đối tới `monocle.db`.

    Raises:
        UnsafeDatabasePathError: Khi đường dẫn nằm trong OneDrive hoặc kho mã và biến
            `MONOCLE_ALLOW_SYNCED_DB` không được đặt.
    """
    cfg = settings if settings is not None else load_settings()
    raw = (cfg.get("database") or {}).get("path") or str(OPERATIONAL_DB_PATH)
    p = Path(raw)
    p = (p if p.is_absolute() else PROJECT_ROOT / p).resolve()
    if is_synced_location(p) and not os.getenv(ALLOW_SYNCED_DB_ENV):
        raise UnsafeDatabasePathError(
            f"DB vận hành trỏ vào {p}, nằm trong OneDrive hoặc kho mã. Đặt biến môi "
            f"trường MONOCLE_DB_PATH={OPERATIONAL_DB_PATH} hoặc sửa database.path trong "
            f"config/settings.yaml. Chỉ đặt {ALLOW_SYNCED_DB_ENV}=1 khi cố ý mở bản sao cũ."
        )
    return p


def load_domain_config(name: str) -> dict:
    """Tải cấu hình chi tiết của một nguồn tin từ thư mục config/domains/.

    Args:
        name: Tên định danh của nguồn tin.

    Returns:
        Dictionary chứa thông số cấu hình của nguồn tin.

    Raises:
        FileNotFoundError: Khi không tìm thấy tệp cấu hình nguồn tin.
        ValueError: Khi tệp cấu hình thiếu các trường thông tin bắt buộc.
    """
    path = DOMAINS_DIR / f"{name}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Domain config not found: {path}")
    cfg = _load_yaml(path)
    missing = [k for k in ("name", "method") if k not in cfg]
    if missing:
        raise ValueError(f"Domain config {path} missing required keys: {missing}")
    cfg.setdefault("enabled", True)
    cfg.setdefault("rate_limit", 3.0)
    cfg.setdefault("timeout", 30)
    return cfg


def list_domains(enabled_only: bool = True) -> list[str]:
    """Liệt kê danh sách tên định danh của tất cả các nguồn tin có cấu hình.

    Args:
        enabled_only: Cờ lọc chỉ lấy các nguồn tin đang kích hoạt.

    Returns:
        Danh sách tên định danh nguồn tin đã sắp xếp.
    """
    if not DOMAINS_DIR.exists():
        return []
    names = []
    for p in sorted(DOMAINS_DIR.glob("*.yaml")):
        cfg = _load_yaml(p)
        if not enabled_only or cfg.get("enabled", True):
            names.append(p.stem)
    return names


def resolve_source_domain(name: str) -> str:
    """Xác định tên miền chính thức của nguồn tin từ tên cấu hình.

    Args:
        name: Tên định danh hoặc tên cấu hình của nguồn tin.

    Returns:
        Chuỗi tên miền đại diện cho nguồn tin trong cơ sở dữ liệu.
    """
    if not name:
        return name
    if "." in name:
        return name

    schema = PROJECT_ROOT / "domains" / name / "schema.yaml"
    domain = str((_load_yaml(schema).get("domain") or "")).strip()
    if domain:
        return domain.removeprefix("www.")

    base_url = str((_load_yaml(DOMAINS_DIR / f"{name}.yaml").get("base_url") or "")).strip()
    if base_url:
        from urllib.parse import urlparse
        netloc = urlparse(base_url).netloc.removeprefix("www.")
        if netloc:
            return netloc

    return f"{name}.vn"


def load_watchlist() -> list[str]:
    """Tải danh sách mã cổ phiếu cần theo dõi từ watchlist.yaml.

    Returns:
        Danh sách mã cổ phiếu viết hoa.
    """
    data = _load_yaml(CONFIG_DIR / "watchlist.yaml")
    return [str(t).upper() for t in data.get("tickers", [])]


def load_secrets() -> dict:
    """Tải thông tin bảo mật và API key từ secrets.yaml.

    Returns:
        Dictionary chứa các khóa và bí mật cấu hình.
    """
    return _load_yaml(CONFIG_DIR / "secrets.yaml")
