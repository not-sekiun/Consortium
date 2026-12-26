from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from langchain.chat_models import init_chat_model

from consortium.harness.config import load_config
from consortium.harness.exceptions import BackendUnavailableError, ModelConfigError

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel


def load_model(
    config_path: str | Path, overrides: dict[str, Any] | None = None
) -> BaseChatModel:
    """Read ``llm.provider``, ``llm.model``, and optional ``llm.options`` from YAML.

    LangChain selects the integration and initializes the client without sending
    a prompt; API keys are read by the integration from the environment.
    """
    llm = load_config(config_path=config_path, overrides=overrides).llm

    provider = llm.provider
    try:
        return init_chat_model(model=llm.model, model_provider=provider, **llm.options)
    except ImportError as exc:
        raise BackendUnavailableError(
            f"The '{provider}' backend is unavailable. "
            f"Install it with: uv sync --all-packages --group harness-{provider}"
        ) from exc
    except Exception as exc:
        # SDK and validation errors may embed credentials from the configuration.
        raise ModelConfigError(
            f"Could not initialize the '{provider}' backend. "
            "Check the credentials and model options."
        ) from exc
