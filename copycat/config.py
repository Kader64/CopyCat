"""Settings. Precedence: environment variables > .env > config/config.yaml > defaults.

Each section has its own env prefix: DISCORD_*, LIMITS_*, CHARACTERS_*, COMMANDS_*, AUDIO_*, WAKE_*,
STT_*, TTS_*, AI_*, RECORD_*, LOG_*, PATHS_*.
"""

from __future__ import annotations

import difflib
import json
import os
from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import (
    BaseSettings,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)


def _csv(value: Any) -> Any:
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            return json.loads(text)
        return [part.strip() for part in text.split(",") if part.strip()]
    return value


class _Section(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", validate_assignment=True
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return env_settings, dotenv_settings, init_settings


class DiscordConfig(_Section):
    model_config = SettingsConfigDict(env_prefix="DISCORD_")

    token: SecretStr = SecretStr("")
    command_prefix: str = "!"
    owner_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)
    auto_leave_minutes: int = Field(5, ge=0)
    require_admin: bool = True  # refuse !join on servers where the bot lacks the Administrator permission

    _csv_owners = field_validator("owner_ids", mode="before")(_csv)


class LimitsConfig(_Section):
    model_config = SettingsConfigDict(env_prefix="LIMITS_")

    # Voice sessions running at the same time, summed over all servers. While one is active, joining
    # another server is refused. -1 = no limit.
    max_voice_sessions: int = Field(1, ge=-1)


class CharactersConfig(_Section):
    model_config = SettingsConfigDict(env_prefix="CHARACTERS_")

    dir: Path = Path("characters")
    default: str = "copycat"          # active character on the very first start


class CommandsConfig(_Section):
    """Command system (``copycat.commands``). Commands and actions are defined in ``commands_file``,
    spoken names of people in ``people_file``."""

    model_config = SettingsConfigDict(env_prefix="COMMANDS_")

    commands_file: Path = Path("config/commands.yaml")
    people_file: Path = Path("config/people.yaml")
    protected_user_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)  # nobody may target these
    actions_enabled: bool = True          # false = the character can only talk
    prompt_max_members: int = Field(25, ge=1)    # members listed to the LLM as possible targets
    prompt_max_channels: int = Field(25, ge=1)   # channels listed to the LLM
    # Anti-spam limits (they bind the bot only; people cannot trigger actions, they can only ask).
    max_actions_per_reply: int = Field(5, ge=1)  # action tags in ONE reply; the rest is dropped
    max_created_channels: int = Field(10, ge=1)  # channels the bot may have created per server at a time
    max_clear_messages: int = Field(50, ge=1, le=100)    # messages it may delete from a channel at once
    history_max_messages: int = Field(20, ge=1, le=100)  # messages it may read from a channel at once
    history_reads_per_reply: int = Field(2, ge=1, le=5)  # channel readings in ONE reply (each costs one more LLM call)
    max_wait_s: float = Field(60.0, ge=1, le=600)        # WAIT: longest pause, and the total pause in ONE reply
    # Gate 2. Gate 1 always runs: the character is told what the speaker may ask for and decides itself.
    # true: additionally refuse at execution time when the speaker lacks the permission (logged).
    enforce_speaker_permissions: bool = False

    _csv_protected = field_validator("protected_user_ids", mode="before")(_csv)


class AudioConfig(_Section):
    model_config = SettingsConfigDict(env_prefix="AUDIO_")

    vad_threshold: float = Field(0.5, ge=0, le=1)
    vad_min_speech_ms: int = Field(200, ge=32)
    vad_pre_roll_ms: int = Field(300, ge=0)
    silence_ms: int = Field(700, ge=100)
    command_silence_ms: int = Field(1200, ge=100)
    max_utterance_ms: int = Field(30000, ge=1000)
    min_utterance_ms: int = Field(350, ge=0)
    min_rms: float = Field(0.004, ge=0)
    speech_prebuffer_ms: int = Field(600, ge=0)   # audio queued before a reply starts playing
    speech_rebuffer_ms: int = Field(400, ge=0)    # audio queued before resuming after an underrun


class WakeConfig(_Section):
    model_config = SettingsConfigDict(env_prefix="WAKE_")

    threshold: float = Field(0.8, ge=0, le=1)
    min_query_words: int = Field(2, ge=1)
    follow_up_timeout_ms: int = Field(6000, ge=500)
    ack_volume: float = Field(0.6, ge=0, le=1)


class STTConfig(_Section):
    model_config = SettingsConfigDict(env_prefix="STT_")

    model: str = "large-v3-turbo"
    device: str = "cuda"
    compute_type: str = "int8_float16"
    beam_size: int = Field(5, ge=1)
    cpu_threads: int = Field(4, ge=0)
    language: str = "en"
    min_language_probability: float = Field(0.4, ge=0, le=1)


class TTSConfig(_Section):
    model_config = SettingsConfigDict(env_prefix="TTS_")

    backend: str = "qwen3"
    url: str = "http://tts:8880"
    model: str = "tts-1"
    sample_rate: int = 24000
    speed: float = Field(1.0, gt=0)
    timeout_s: float = Field(60.0, gt=0)


class AIConfig(_Section):
    model_config = SettingsConfigDict(env_prefix="AI_")

    nim_base_url: str = "https://integrate.api.nvidia.com/v1"
    nim_api_key: SecretStr = SecretStr("")
    primary_model: str = "nvidia/nemotron-3.5-lightning-30b-a3b"
    fallback_models: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["google/gemma-3-12b-it", "z-ai/glm-5.3-flash"]
    )
    max_tokens: int = Field(1024, ge=16)
    # Extra fields merged into EVERY chat request. The default switches hidden reasoning off: for a live voice bot
    # it only costs seconds of silence and can use up max_tokens before any visible word (empty or cut-off replies).
    # A model that rejects a field is detected automatically and gets it left out from then on.
    extra_body: dict[str, Any] = Field(default_factory=lambda: {"chat_template_kwargs": {"enable_thinking": False}})
    # Per-model overrides of extra_body (top-level keys), e.g. {"some/model": {"chat_template_kwargs": {"enable_thinking": true}}}
    model_extra_body: dict[str, dict[str, Any]] = Field(default_factory=dict)
    temperature: float = Field(0.8, ge=0, le=2)
    top_p: float = Field(0.9, gt=0, le=1)
    connect_timeout_s: float = Field(3.0, gt=0)
    first_token_timeout_s: float = Field(4.0, gt=0)    # no sign of life (thinking counts) by then = next model
    thinking_timeout_s: float = Field(20.0, gt=0)      # a thinking model must begin its answer by then
    request_timeout_s: float = Field(6.0, gt=0)        # longest silence mid-answer, then the rest is asked for again
    check_timeout_s: float = Field(6.0, gt=0)          # check of one model at startup and by !model
    max_retries_per_model: int = Field(1, ge=0)        # same model again after a quick error, never after a timeout
    retry_backoff_base_s: float = Field(0.5, ge=0)
    conversation_turns: int = Field(15, ge=1)

    _csv_models = field_validator("fallback_models", mode="before")(_csv)

    @property
    def all_models(self) -> list[str]:
        models: list[str] = []
        for m in [self.primary_model, *self.fallback_models]:
            if m and m not in models:
                models.append(m)
        return models


class RecordConfig(_Section):
    """``!record``: voice samples of people."""

    model_config = SettingsConfigDict(env_prefix="RECORD_")

    dir: Path = Path("records")
    max_s: int = Field(30, ge=1, le=600)           # longest recording, also the default; pauses do not count
    warn_s: float = Field(3.0, ge=0)               # warning in the chat before the length is reached (0 = none)
    max_wait_s: float = Field(300.0, ge=1)         # a recording ends by itself after this time, pauses included


class LoggingConfig(_Section):
    model_config = SettingsConfigDict(env_prefix="LOG_")

    level: str = "INFO"

    @field_validator("level")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.upper()


class PathsConfig(_Section):
    model_config = SettingsConfigDict(env_prefix="PATHS_")

    models_dir: Path = Path("models")
    data_dir: Path = Path("data")


_SECTIONS: dict[str, type[_Section]] = {
    "discord": DiscordConfig,
    "limits": LimitsConfig,
    "characters": CharactersConfig,
    "commands": CommandsConfig,
    "audio": AudioConfig,
    "wake": WakeConfig,
    "stt": STTConfig,
    "tts": TTSConfig,
    "ai": AIConfig,
    "record": RecordConfig,
    "logging": LoggingConfig,
    "paths": PathsConfig,
}


class Settings(BaseModel):
    discord: DiscordConfig
    limits: LimitsConfig
    characters: CharactersConfig
    commands: CommandsConfig
    audio: AudioConfig
    wake: WakeConfig
    stt: STTConfig
    tts: TTSConfig
    ai: AIConfig
    record: RecordConfig
    logging: LoggingConfig
    paths: PathsConfig

    @classmethod
    def load(cls, config_file: str | Path | None = None) -> Settings:
        path = Path(config_file or os.getenv("COPYCAT_CONFIG_FILE", "config/config.yaml"))
        raw = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else {}
        unknown = set(raw) - set(_SECTIONS)
        if unknown:
            raise ValueError(f"{path}: unknown config sections: {sorted(unknown)}")
        for name, model in _SECTIONS.items():
            for key in sorted(set(raw.get(name) or {}) - set(model.model_fields)):
                close = difflib.get_close_matches(key, model.model_fields, n=1)
                raise ValueError(f"{path}: unknown setting {name}.{key}" + (f", did you mean {close[0]}?" if close else ""))
        return cls(**{name: model(**(raw.get(name) or {})) for name, model in _SECTIONS.items()})

    def validate_for_run(self) -> None:
        missing = []
        if not self.discord.token.get_secret_value().strip():
            missing.append("DISCORD_TOKEN")
        if not self.ai.nim_api_key.get_secret_value().strip():
            missing.append("AI_NIM_API_KEY")
        if missing:
            raise ValueError("Missing required settings: " + ", ".join(missing))
