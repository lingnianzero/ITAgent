from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", env_file_encoding="utf-8", validate_assignment=True
    )
    llm_base_url: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = ""
    llm_timeout_seconds: float = Field(default=60, gt=0, le=300)
    llm_max_output_tokens: int = Field(default=2048, ge=64, le=16384)
    llm_max_concurrency: int = Field(default=2, ge=1, le=8)
    app_data_dir: Path = Path("var")
    app_demo_mode: bool = True
    demo_admin_password: SecretStr = SecretStr("")
    demo_alice_password: SecretStr = SecretStr("")
    demo_bob_password: SecretStr = SecretStr("")
    demo_vpn_status: Literal["operational", "outage", "unavailable"] = "operational"
    embedding_backend: str = "fake"
    embedding_model_path: Path | None = None
    embedding_max_length: int = Field(default=512, ge=32, le=512)
    embedding_cpu_threads: int = Field(default=2, ge=1, le=16)
    embedding_query_timeout_seconds: float = Field(default=120, gt=0, le=600)
    flow_max_response_chars: int = Field(default=60000, ge=1000, le=500000)
    reviewer_max_output_tokens: int = Field(default=4096, ge=64, le=65536)
    reviewer_reasoning_effort: Literal["none", "low", "high"] = "none"
    reviewer_enabled: bool = True
    reviewer_max_revisions: int = Field(default=1, ge=0, le=1)
    reviewer_max_context_chars: int = Field(default=80000, ge=1000, le=200000)
    langsmith_tracing: bool = False

    @property
    def model_configured(self) -> bool:
        return bool(self.llm_base_url and self.llm_api_key.get_secret_value() and self.llm_model)

    def initialize(self) -> None:
        if not self.app_demo_mode:
            raise ValueError("Only the synthetic demo environment is implemented")
        self.app_data_dir.mkdir(parents=True, exist_ok=True)


def project_root() -> Path:
    # Source checkout is the supported distribution: includes versioned synthetic data.
    return Path(__file__).resolve().parents[2]
