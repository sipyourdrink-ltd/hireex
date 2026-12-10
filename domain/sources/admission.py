"""Reviewed repository-bundled source modules, not an executable installer.

Updating a module requires updating its explicit version and digest in the
same reviewed release. Unknown files are never candidates for execution.
The loader compiles the verified bytes rather than reopening the path after
verification, so the executed code is exactly the admitted content.
"""

from __future__ import annotations

import hashlib
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType


@dataclass(frozen=True, slots=True)
class SourceAdmission:
    name: str
    label: str
    module: str
    version: str
    sha256: str
    provenance: str
    adapter_license: str
    data_terms: str
    capabilities: tuple[str, ...]


# Adapter versions are internal compatibility versions, not claims that an
# upstream package or release tag exists. The module is written in this repo.
ADMISSIONS = (
    SourceAdmission(
        name="jobicy",
        label="Jobicy",
        module="jobicy",
        version="1.0.0",
        sha256="1ebd7129c96677f04128d53047edb2e68537203cc8fc91431d4dded4ad841b33",
        provenance="https://github.com/sipyourdrink-ltd/hireex",
        adapter_license="LicenseRef-Hireex-JSL-1.0",
        data_terms="https://github.com/Jobicy/remote-jobs-api#fair-use",
        capabilities=(
            "GET https://jobicy.com/robots.txt",
            "GET https://jobicy.com/api/jobs (public, no credentials)",
            "source-global PostgreSQL cadence timestamp",
        ),
    ),
)


class AdmissionError(ValueError):
    """A bundled source did not match the reviewed admission record."""


def load_verified(admission: SourceAdmission, root: Path) -> ModuleType:
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", admission.module):
        raise AdmissionError("invalid admitted module")
    if not re.fullmatch(r"[0-9a-f]{64}", admission.sha256):
        raise AdmissionError("invalid admitted digest")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", admission.version):
        raise AdmissionError("invalid admitted version")
    path = root / f"{admission.module}.py"
    if path.is_symlink() or not path.is_file():
        raise AdmissionError("admitted module must be a regular bundled file")
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != admission.sha256:
        raise AdmissionError("admitted module content hash does not match")
    name = f"domain.sources.{admission.module}"
    module = ModuleType(name)
    module.__file__ = str(path)
    module.__package__ = "domain.sources"
    previous = sys.modules.get(name)
    sys.modules[name] = module
    try:
        exec(compile(payload, str(path), "exec"), module.__dict__)
    except BaseException:
        if previous is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = previous
        raise
    return module
