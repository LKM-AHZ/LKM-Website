"""Check the backend's configured PostgreSQL connection before local startup."""

import asyncio
import sys
from pathlib import Path

import asyncpg

BACKEND_DIR = Path(__file__).resolve().parents[1] / "LKM-service"
sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings  # noqa: E402
from app.secrets import reveal  # noqa: E402


async def check_database() -> None:
    for host, port, database, user, password in (
        (
            settings.db_host,
            settings.db_port,
            settings.db_name,
            settings.db_user,
            settings.db_password,
        ),
        (
            settings.auth_db_host,
            settings.auth_db_port,
            settings.auth_db_name,
            settings.auth_db_user,
            settings.auth_db_password,
        ),
    ):
        connection = await asyncpg.connect(
            host=host,
            port=port,
            database=database,
            user=user,
            password=reveal(password),
            timeout=3,
        )
        try:
            await connection.execute("SELECT 1")
        finally:
            await connection.close()


def _endpoint(host: str, port: int, database: str) -> str:
    return f"{host}:{port}/{database}"


def main() -> int:
    try:
        asyncio.run(check_database())
    except (OSError, asyncpg.PostgresError, TimeoutError) as exc:
        print(f"[lkm:error] 无法连接 PostgreSQL（{type(exc).__name__}）", file=sys.stderr)
        print(
            f"[lkm:error]   业务库: {_endpoint(settings.db_host, settings.db_port, settings.db_name)}",
            file=sys.stderr,
        )
        print(
            f"[lkm:error]   认证库: {_endpoint(settings.auth_db_host, settings.auth_db_port, settings.auth_db_name)}",
            file=sys.stderr,
        )
        print("[lkm:hint] 请依次检查：", file=sys.stderr)
        print("[lkm:hint]   1. PostgreSQL 是否已启动且允许该地址连接", file=sys.stderr)
        print("[lkm:hint]   2. LKM-service/.env 中 LKM_DB_* / LKM_AUTH_DB_* 是否正确", file=sys.stderr)
        print(
            "[lkm:hint]   3. 使用本地开发库时（Linux/macOS）运行：./scripts/start_dev_db.sh",
            file=sys.stderr,
        )
        print("[lkm:hint] 详见 docs/development/DEVELOPMENT.md", file=sys.stderr)
        return 1
    print("[lkm] PostgreSQL 业务库与认证库均可连接")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
