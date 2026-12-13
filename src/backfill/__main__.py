# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Entry point for ``python -m backfill``: runs the same command line as the ``backfill`` script."""

from backfill.cli import main

raise SystemExit(main())
