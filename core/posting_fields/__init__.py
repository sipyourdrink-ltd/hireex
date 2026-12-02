"""Clean-room structuring of raw job-posting text into backend-defined fields."""

from __future__ import annotations

from core.posting_fields.model_client import (
    ModelCallRequest,
    ModelCallResponse,
    UserModelSelection,
    resolve_user_model_selection,
)
from core.posting_fields.models import (
    STRUCTURED_FIELD_NAMES,
    PostingFieldRecord,
    StructuringStatus,
)
from core.posting_fields.service import (
    ExtractionAccuracyReport,
    apply_user_correction,
    evaluate_fixture_accuracy,
    make_discovery_post_ingest_hook,
    merge_effective_fields,
    structure_postings_batch,
    structure_single_posting,
    validate_and_ground_extraction,
)

__all__ = [
    "STRUCTURED_FIELD_NAMES",
    "ExtractionAccuracyReport",
    "ModelCallRequest",
    "ModelCallResponse",
    "PostingFieldRecord",
    "StructuringStatus",
    "UserModelSelection",
    "apply_user_correction",
    "evaluate_fixture_accuracy",
    "make_discovery_post_ingest_hook",
    "merge_effective_fields",
    "resolve_user_model_selection",
    "structure_postings_batch",
    "structure_single_posting",
    "validate_and_ground_extraction",
]
