# Release numbering

Hireex release numbers approach 1 and never reach it. This page is the rule for
choosing the next number and for writing it in tags, packages and images.

Russian: [docs/ru/versioning.md](ru/versioning.md).

## The sequence

A release number is `0.` followed by zero or more nines and one final digit
from 1 to 9:

`0.1` → `0.2` → … → `0.9` → `0.91` → `0.92` → … → `0.99` → `0.991` → …

Each release takes the next number. After a number that ends in 9, the next one
adds a digit. There is no `1.0`.

| Release | Number |
|---|---|
| 1 | `0.1` |
| 9 | `0.9` |
| 10 | `0.91` |
| 18 | `0.99` |
| 19 | `0.991` |
| 27 | `0.999` |

The digit 0 never follows the point, so `0.10` and `0.90` are not release
numbers.

## Where the number is written

| Place | Form | Example |
|---|---|---|
| Release notes and documentation | release number | `0.91` |
| `pyproject.toml`, `web/package.json` | number plus a patch segment | `0.91.0` |
| Git tag, image tag, `HIREEX_VERSION` | the same with `v` | `v0.91.0` |

The three forms name one release. There is no separate mapping table.

## What moves the number

- A release that changes what a user or an operator sees or does takes the next
  number, with patch segment `0`.
- A fix to the latest release keeps the number and raises the patch segment:
  `0.91.0` → `0.91.1`.
- A release candidate is `v0.92.0-rc.1` as a tag and in `web/package.json`, and
  `0.92.0rc1` in `pyproject.toml`. Python and npm order it before `0.92.0`;
  `git tag --sort=v:refname` does so only with `versionsort.suffix` set to
  `-rc`.

## Ordering and limits

The sequence increases under every rule that tools apply to it: Python version
comparison, npm semver, `git tag --sort=v:refname`, decimal value and plain
string order.

- Write the number as a string and quote it in YAML. Read as a floating-point
  value, a long release number rounds to 1.
- npm accepts a numeric segment up to 2^53 − 1. That covers the first 135
  releases in `web/package.json`. Python packaging and git tags have no such
  limit.

## What the number does not say

The number gives the order of releases. It does not say whether a release is
compatible with the one before it; the release notes do.

Parts that others build against state their own versions:

- each bundled source adapter has an internal compatibility version, described
  in the [source extension contract](source-extension-contract.md);
- the Claude plugin in `plugins/hireex` has its own version in its manifest.

## Check

`scripts/check_version.py` checks that `pyproject.toml` and `web/package.json`
hold the same release and that it follows this rule. With `--tag` it also checks
a git tag against them. With `--existing-tags` it checks that the tag is the
next step after the highest existing one. The release workflow runs it before
building the image.

```sh
python3 scripts/check_version.py
python3 scripts/check_version.py --tag v0.91.0
git tag --list | python3 scripts/check_version.py --tag v0.91.0 --existing-tags -
```
