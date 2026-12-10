"""服务配置加载模块。"""

from dataclasses import dataclass
import os


@dataclass(frozen=True)
class Settings:
    database_url: str

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=os.getenv(
                "DATABASE_URL",
                "postgresql+psycopg://postgres@127.0.0.1:5432/clawhunt_2496_test",
            )
        )
