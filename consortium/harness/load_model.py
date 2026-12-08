from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from langchain.chat_models import init_chat_model
from pydantic import ValidationError

from consortium.harness.config import HarnessConfig
from consortium.harness.exceptions import BackendUnavailableError, ModelConfigError

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel


def load_model(config_path: str | Path) -> BaseChatModel:
    """Read ``llm.provider``, ``llm.model``, and optional ``llm.options`` from YAML.

    LangChain selects the integration and initializes the client without sending
    a prompt; API keys are read by the integration from the environment.
    """
    path = Path(config_path)
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError) as exc:
        raise ModelConfigError(f"Cannot read config file '{path}': {exc}") from exc
    except yaml.YAMLError as exc:
        raise ModelConfigError(f"Invalid YAML in config file '{path}'.") from exc

    try:
        llm = HarnessConfig.model_validate(config).llm
    except ValidationError as exc:
        raise ModelConfigError(f"Invalid model config '{path}': {exc}") from exc

    provider = llm.provider
    try:
        return init_chat_model(model=llm.model, model_provider=provider, **llm.options)
    except ImportError as exc:
        raise BackendUnavailableError(
            f"The '{provider}' backend is unavailable. "
            f"Install its extra with: uv sync --all-packages --extra {provider}. "
            f"Alternatively, add the LangChain extra with: uv add --package consortium.harness 'langchain[{provider}]'."
        ) from exc
    except Exception as exc:
        # SDK and validation errors may embed credentials from the configuration.
        raise ModelConfigError(
            f"Could not initialize the '{provider}' backend. "
            "Check the credentials and model options."
        ) from exc
