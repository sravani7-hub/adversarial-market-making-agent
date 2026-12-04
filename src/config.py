"""Configuration management using Pydantic Settings."""

from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
import yaml


class MarketMakingConfig(BaseSettings):
    """Market making strategy parameters."""

    base_spread_bps: int = Field(default=5, ge=1, le=1000)
    max_spread_multiplier: float = Field(default=10.0, ge=1.0, le=100.0)
    target_position: int = Field(default=1000, ge=1)
    max_position: int = Field(default=5000, ge=1)
    min_quote_size: int = Field(default=10, ge=1)
    max_quote_size: int = Field(default=1000, ge=1)
    quote_refresh_ms: int = Field(default=100, ge=1, le=10000)
    max_quote_age_ms: int = Field(default=1000, ge=10, le=60000)
    kappa: Decimal = Field(default=Decimal("0.5"), ge=Decimal("0"))

    @field_validator("max_position")
    @classmethod
    def max_position_ge_target(cls, v: int, info) -> int:
        target = info.data.get("target_position", 1000)
        if v < target:
            raise ValueError("max_position must be >= target_position")
        return v


class RiskConfig(BaseSettings):
    """Risk management parameters."""

    max_daily_loss: Decimal = Field(default=Decimal("10000.0"), ge=Decimal("0"))
    max_intraday_drawdown: Decimal = Field(default=Decimal("5000.0"), ge=Decimal("0"))
    position_limit_buffer: float = Field(default=0.9, gt=0.0, le=1.0)
    loss_limit_buffer: float = Field(default=0.9, gt=0.0, le=1.0)


class FairValueConfig(BaseSettings):
    """Fair value estimation parameters."""

    ewma_alpha: float = Field(default=0.1, gt=0.0, lt=1.0)
    ewma_spread_alpha: float = Field(default=0.15, gt=0.0, lt=1.0)
    ofi_window: int = Field(default=100, ge=1, le=10000)
    asymmetry_window: int = Field(default=20, ge=1, le=1000)
    vpin_window: int = Field(default=50, ge=1, le=1000)
    kappa: Decimal = Field(default=Decimal("0.5"), ge=Decimal("0"))
    alpha_inventory: Decimal = Field(default=Decimal("0.3"), ge=Decimal("0"), le=Decimal("1"))
    beta_ofi: Decimal = Field(default=Decimal("0.2"), ge=Decimal("0"), le=Decimal("1"))
    gamma_momentum: Decimal = Field(default=Decimal("0.1"), ge=Decimal("0"), le=Decimal("1"))


class AdverseSelectionConfig(BaseSettings):
    """Adverse selection protection parameters."""

    vpin_threshold: Decimal = Field(default=Decimal("0.7"), ge=Decimal("0"), le=Decimal("1"))
    vpin_widen_multiplier: float = Field(default=2.0, ge=1.0, le=10.0)
    asymmetry_window: int = Field(default=20, ge=1, le=1000)
    asymmetry_threshold: Decimal = Field(default=Decimal("0.6"), ge=Decimal("0"), le=Decimal("1"))
    max_toxic_fills: int = Field(default=5, ge=0, le=100)
    toxic_cooldown_ms: int = Field(default=5000, ge=100, le=60000)


class ExchangeConfig(BaseSettings):
    """Exchange simulation parameters."""

    tick_size: Decimal = Field(default=Decimal("0.01"), gt=Decimal("0"))
    lot_size: int = Field(default=1, ge=1)
    base_latency_us: int = Field(default=100, ge=0, le=1000000)
    latency_jitter_us: int = Field(default=50, ge=0, le=1000000)
    fill_probability: float = Field(default=0.3, ge=0.0, le=1.0)
    adverse_selection_probability: float = Field(default=0.1, ge=0.0, le=1.0)
    seed: int = Field(default=42, ge=0)


class AgentSettings(BaseSettings):
    """Runtime settings for the simulation agent."""

    symbol: str = Field(default="ASSET-USD", min_length=1)
    seed: int = Field(default=42, ge=0)
    run_duration_seconds: int = Field(default=60, ge=1, le=86400)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(default="INFO")
    output_dir: Path = Field(default=Path("./output"))


class AgentConfig(BaseSettings):
    """Complete application configuration."""

    # `symbol` is retained as a compatibility input for callers that used the
    # original flat constructor; runtime code reads agent.symbol.
    symbol: str | None = None
    agent: AgentSettings = Field(default_factory=AgentSettings)
    market_making: MarketMakingConfig = Field(default_factory=MarketMakingConfig)
    risk: RiskConfig = Field(default_factory=RiskConfig)
    fair_value: FairValueConfig = Field(default_factory=FairValueConfig)
    adverse_selection: AdverseSelectionConfig = Field(default_factory=AdverseSelectionConfig)
    exchange: ExchangeConfig = Field(default_factory=ExchangeConfig)

    model_config = SettingsConfigDict(
        env_prefix="MARKET_MAKER_",
        nested_model_default_partial_update=True,
        extra="forbid",
    )

    @model_validator(mode="after")
    def apply_legacy_symbol(self):
        if self.symbol:
            self.agent.symbol = self.symbol
        self.exchange.seed = self.agent.seed
        return self

    @property
    def effective_max_position(self) -> int:
        """Effective position limit with buffer."""
        return int(self.market_making.max_position * self.risk.position_limit_buffer)

    @property
    def effective_max_loss(self) -> Decimal:
        """Effective loss limit with buffer."""
        return self.risk.max_daily_loss * Decimal(str(self.risk.loss_limit_buffer))


def load_config(config_path: str | Path | None = None) -> AgentConfig:
    """Load configuration from YAML file."""
    path = Path(config_path) if config_path else Path("config.yaml")
    if path.exists():
        with path.open("r", encoding="utf-8") as config_file:
            values = yaml.safe_load(config_file) or {}
        return AgentConfig(**values)
    return AgentConfig()

# Backwards-compatible nested spelling used by earlier callers.
AgentConfig.AgentSettings = AgentSettings
