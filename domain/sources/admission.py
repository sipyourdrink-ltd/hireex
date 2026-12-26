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
        version="1.1.0",
        sha256="a4d5520fdd16ea4eea00f2fae0383101aee44ca4c0e2ed81e17bebf0e049e84c",
        provenance="https://github.com/sipyourdrink-ltd/hireex",
        adapter_license="LicenseRef-Hireex-JSL-1.0",
        data_terms="https://github.com/Jobicy/remote-jobs-api#fair-use",
        capabilities=(
            "GET https://jobicy.com/robots.txt",
            "GET https://jobicy.com/api/jobs (public, no credentials)",
            "GET https://jobicy.com/api/jobs/status (public IDs, no credentials)",
            "shared Jobicy posting status and recheck time",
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
