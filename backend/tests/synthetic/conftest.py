"""
conftest.py — test-wide fixtures and SDV module stubbing.

SDV (Synthetic Data Vault) takes 20–60 seconds to import because it pulls in
copulas, sdmetrics, rdt, and on some installs PyTorch. Unit tests don't need
the real SDV — they need to verify OUR code logic. We stub the entire sdv
package tree here so imports resolve instantly.

This file is automatically loaded by pytest before any test module is imported.
"""
from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock


def _make_sdv_stub() -> None:
    """
    Register lightweight MagicMock modules for every sdv sub-package that
    synthesizer.py, profiler.py, sampler.py, or api/synthetic.py might import.
    """
    # Top-level sdv
    sdv = types.ModuleType("sdv")

    # sdv.metadata
    sdv_metadata = types.ModuleType("sdv.metadata")
    MockMultiTableMetadata = MagicMock(name="MultiTableMetadata")
    sdv_metadata.MultiTableMetadata = MockMultiTableMetadata
    MockMetadata = MagicMock(name="Metadata")
    sdv_metadata.Metadata = MockMetadata
    sdv.metadata = sdv_metadata

    # sdv.multi_table
    sdv_multi_table = types.ModuleType("sdv.multi_table")
    MockHMA = MagicMock(name="HMASynthesizer")
    sdv_multi_table.HMASynthesizer = MockHMA
    sdv_multi_table.GaussianCopulaSynthesizer = MagicMock(name="GaussianCopulaSynthesizer")
    sdv.multi_table = sdv_multi_table

    # sdv.constraints
    sdv_constraints = types.ModuleType("sdv.constraints")
    sdv_constraints.ScalarRange = MagicMock(name="ScalarRange")
    sdv_constraints.FixedNullRatio = MagicMock(name="FixedNullRatio")
    sdv.constraints = sdv_constraints

    # sdv.cag (Constraint-Augmented Generation)
    sdv_cag = types.ModuleType("sdv.cag")
    sdv_cag.FixedCombinations = MagicMock(name="FixedCombinations")
    sdv.cag = sdv_cag

    # sdv.evaluation.multi_table
    sdv_evaluation = types.ModuleType("sdv.evaluation")
    sdv_evaluation_multi = types.ModuleType("sdv.evaluation.multi_table")
    mock_report = MagicMock()
    mock_report.get_score.return_value = 0.85
    sdv_evaluation_multi.evaluate_quality = MagicMock(return_value=mock_report)
    sdv_evaluation.multi_table = sdv_evaluation_multi
    sdv.evaluation = sdv_evaluation

    # Register all in sys.modules
    sys.modules.setdefault("sdv", sdv)
    sys.modules.setdefault("sdv.metadata", sdv_metadata)
    sys.modules.setdefault("sdv.multi_table", sdv_multi_table)
    sys.modules.setdefault("sdv.constraints", sdv_constraints)
    sys.modules.setdefault("sdv.cag", sdv_cag)
    sys.modules.setdefault("sdv.evaluation", sdv_evaluation)
    sys.modules.setdefault("sdv.evaluation.multi_table", sdv_evaluation_multi)

    # sdv.utils
    sdv_utils = types.ModuleType("sdv.utils")
    sdv_utils.drop_unknown_references = MagicMock(
        name="drop_unknown_references",
        side_effect=lambda data, metadata, **kwargs: data,
    )
    sdv.utils = sdv_utils
    sys.modules.setdefault("sdv.utils", sdv_utils)

    # Also stub snowflake.connector (only needed for integration tests)
    if "snowflake" not in sys.modules:
        sf = types.ModuleType("snowflake")
        sf_connector = types.ModuleType("snowflake.connector")
        sf_connector.connect = MagicMock(name="snowflake.connector.connect")
        sf.connector = sf_connector
        sys.modules.setdefault("snowflake", sf)
        sys.modules.setdefault("snowflake.connector", sf_connector)


# Run immediately when pytest loads this file
_make_sdv_stub()
