"""LLM-layer errors shared by the backend, the settings store and routes.

Every LLM call made on behalf of a user runs on that user's own provider
key. There is no operator-key fallback and no metered resale of model
access: without a stored key the call fails with
:class:`UserApiKeyMissingError`, which the API maps to a 400 response
(``kind = "llm_key_missing"``) asking the user to add their key.
"""

from __future__ import annotations

from typing import Any


class UserApiKeyMissingError(RuntimeError):
    """An LLM call was made for a user who has no model-provider key on file.

    Calls made for a user run only on that user's own key; the operator's
    ``OPENROUTER_API_KEY`` is never used in its place. Raised when a
    backend is built for a user without a key, on a call after the user's
    key was removed, and by route-level pre-checks before LLM work is
    queued. Not retryable: the user has to add a key in settings first.
    """

    def __init__(
        self, user_id: Any | None = None, *, lookup_failed: bool = False
    ) -> None:
        if lookup_failed:
            message = (
                "Could not load this user's model-provider API key, and the "
                "operator key is not used in its place. If none is set, add "
                "your model-provider API key in settings."
            )
        else:
            message = (
                "No model-provider API key on file for this user: add your "
                "model-provider API key in settings."
            )
        super().__init__(message)
        self.user_id = user_id
        self.lookup_failed = lookup_failed


class LLMBlockedDuringImpersonationError(RuntimeError):
    """A model call was attempted while an admin impersonates the user.

    The call would run on the impersonated user's own provider key, which
    the operator must not spend. Raised by the API's LLM-route guard and by
    the backend constructor / bearer resolver; the API maps it to a 403
    response (``kind = "llm_blocked_during_impersonation"``).
    """

    def __init__(
        self, user_id: Any | None = None, *, actor_id: Any | None = None
    ) -> None:
        super().__init__(
            "Model calls are disabled while an admin is impersonating this "
            "user: they would run on the user's own provider key. Stop "
            "impersonating to use this feature."
        )
        self.user_id = user_id
        self.actor_id = actor_id


__all__ = ["LLMBlockedDuringImpersonationError", "UserApiKeyMissingError"]
