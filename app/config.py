"""Configuration settings for the auth backend."""

from functools import lru_cache
from ipaddress import ip_address

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings with modern Pydantic v2 configuration."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # Database - PostgreSQL only
    database_url: str = Field(
        default="postgresql://auth_user:auth_password@db:5432/auth_backend",
        description="PostgreSQL database connection URL",
    )
    db_pool_size: int = Field(
        default=5,
        ge=1,
        le=50,
        description="Database connection pool size",
    )
    db_max_overflow: int = Field(
        default=10,
        ge=0,
        le=100,
        description="Maximum overflow connections beyond pool_size",
    )
    db_pool_timeout: int = Field(
        default=30,
        ge=5,
        le=300,
        description="Seconds to wait before timing out on getting a connection from pool",
    )

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, v: str) -> str:
        """Validate database URL format."""
        v = v.strip()
        if not v.startswith(("postgresql://", "postgresql+")):
            raise ValueError("Invalid database URL. Must start with postgresql://")
        return v

    # Auth settings
    auth_duration: int = Field(
        default=180,
        ge=30,
        le=3600,
        description="Default X-AuthDuration in seconds (3 minutes)",
    )
    session_cleanup_interval: int = Field(
        default=60,
        ge=10,
        le=600,
        description="Cleanup expired sessions interval in seconds",
    )

    nimble_management_url: str | None = Field(
        default=None, validation_alias=AliasChoices("NIMBLE_MANAGEMENT_URL", "nimble_management_url")
    )
    nimble_management_token: str | None = Field(
        default=None, validation_alias=AliasChoices("NIMBLE_MANAGEMENT_TOKEN", "nimble_management_token")
    )
    nimble_callback_ip: str = Field(
        default="", validation_alias=AliasChoices("NIMBLE_CALLBACK_IP", "nimble_callback_ip")
    )
    flussonic_callback_ip: str = Field(
        default="", validation_alias=AliasChoices("FLUSSONIC_CALLBACK_IP", "flussonic_callback_ip")
    )
    nimble_startup_grace: int = Field(
        default=15, ge=1, le=300, validation_alias=AliasChoices("NIMBLE_STARTUP_GRACE", "nimble_startup_grace")
    )

    # Logging
    log_level: str = Field(
        default="INFO",
        pattern="^(DEBUG|INFO|WARNING|ERROR|CRITICAL)$",
        description="Logging level",
        validation_alias=AliasChoices("LOG_LEVEL", "log_level"),
    )
    enable_access_logs: bool = Field(
        default=True,
        description="Enable access logging to database",
    )
    log_retention_days: int = Field(
        default=3,
        ge=1,
        le=365,
        description="Number of days to retain access logs in database",
    )
    log_cleanup_interval: int = Field(
        default=3600,
        ge=60,
        le=86400,
        description="How often to cleanup old logs in seconds (default: 3600 = 1 hour)",
    )

    # API settings
    api_host: str = Field(
        default="0.0.0.0",
        description="API host binding",
    )
    api_port: int = Field(
        default=8090,
        ge=1024,
        le=65535,
        description="API port",
    )

    # Security
    api_key: str | None = Field(
        default=None,
        description="API key for management endpoints (optional)",
    )

    @field_validator("nimble_callback_ip", "flussonic_callback_ip")
    @classmethod
    def validate_callback_ip(cls, value: str) -> str:
        return str(ip_address(value.strip())) if value.strip() else ""

    def require_playback_settings(self) -> None:
        missing = [name for name, value in (
            ("NIMBLE_MANAGEMENT_URL", self.nimble_management_url),
            ("NIMBLE_CALLBACK_IP", self.nimble_callback_ip),
            ("FLUSSONIC_CALLBACK_IP", self.flussonic_callback_ip),
        ) if not value or not value.strip()]
        if missing:
            raise RuntimeError(f"Missing required playback settings: {', '.join(missing)}")


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()
