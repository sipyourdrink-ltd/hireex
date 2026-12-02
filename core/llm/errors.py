"""LLM-layer errors shared by the backend, the settings store and routes.

Every LLM call made on behalf of a user runs on that user's own provider
key or on the user's own local model server. There is no operator-key
fallback and no metered resale of model access: without a configured
provider the call fails with :class:`UserApiKeyMissingError`, which the
API maps to a 400 response (``kind = "llm_key_missing"``) telling the
user that AI features are off until they add a key or choose a local
model in settings.
"""

from __future__ import annotations

from typing import Any


class UserApiKeyMissingError(RuntimeError):
    """An LLM call was made for a user with no configured model provider.

    Calls made for a user run only on that user's own key or local model;
    the operator's ``OPENROUTER_API_KEY`` is never used in their place.
    Raised when a backend is built for a user without a provider, on a call
    after the user's key was removed, and by route-level pre-checks before
    LLM work is queued. Not retryable: the user has to configure a
    provider in settings first.
    """

    def __init__(
        self,
        user_id: Any | None = None,
        *,
        lookup_failed: bool = False,
        local_model_missing: bool = False,
    ) -> None:
        if lookup_failed:
            message = (
                "Could not load this user's model-provider API key, and the "
                "operator key is not used in its place. If none is set, add "
                "your model-provider API key in settings."
            )
        elif local_model_missing:
            message = (
                "AI features are off: local models are selected but no model "
                "is chosen. Choose a local model in settings."
            )
        else:
            message = (
                "No model-provider API key on file for this user: add your "
                "model-provider API key in settings, or choose a local model."
            )
        super().__init__(message)
        self.user_id = user_id
        self.lookup_failed = lookup_failed
        self.local_model_missing = local_model_missing


__all__ = ["UserApiKeyMissingError"]
