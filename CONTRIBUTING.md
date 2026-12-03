# Contributing to Fund Analyzer

Thanks for your interest. This document covers the practical steps; the legal
terms are in [`CLA.md`](CLA.md).

## Before you start

- **Open an issue first** for anything beyond a small fix, so the approach can
  be agreed before you spend time on it.
- **Licence.** The project is AGPL-3.0-or-later, with a separate commercial
  licence offered by the maintainer. All code contributions must therefore be
  covered by [`CLA.md`](CLA.md). Pull requests that do not include the
  agreement line are not merged.
- **No scraped data.** Do not commit market data, databases under `data/`, or
  generated reports under `output/`; they are git-ignored on purpose and are
  subject to the upstream data providers' terms.

## Development setup

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows; use source .venv/bin/activate elsewhere
pip install -r requirements.txt
```

Python 3.10 is the reference interpreter.

## Tests

```bash
python -m pytest -q
```

Run the full suite before opening a pull request. The suite is large (thousands
of tests); failing or newly skipped tests must be explained in the pull request.

## Code style

- Match the surrounding module. The codebase uses type hints, `dataclasses`
  where practical, and short docstrings on public functions.
- Keep SQLite schema changes in a new `MIGRATION_0NN` following the existing
  pattern in `fa/data/`; never edit an already-shipped migration.
- User-facing strings and documentation are in Traditional Chinese; code
  comments may be English.
- Add tests to `tests/` for new behaviour; do not weaken existing assertions.

## New source files

Every new Python file starts with the licence header:

```python
# Fund Analyzer
# Copyright (C) 2026 zhengwaihongben
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
```

## Pull requests

- One logical change per pull request.
- Describe the problem, the change, and how you verified it.
- Reference the issue number.
- By submitting, you confirm you have read and agree to [`CLA.md`](CLA.md).
