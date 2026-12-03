#!/usr/bin/env python3
"""scripts/tools/thermal_analysis.py: offline thermal analysis (calibration, exposure, historical).

Reads a snapshot of a recording store and writes only to the analysis store. See
extensions/thermal_exposure/analysis/cli.py for the options.
"""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from extensions.thermal_exposure.analysis.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
