#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
biacore_ingest.py — Stage 1：Biacore（多台共用）数据采集与校验入口

核心采集与校验引擎位于 tools/tree_ingest.py（与 SpectraMax 等目录树型仪器共用）。
数据源实测与部署说明见 docs/source-survey-biacore.md 与 docs/SETUP-biacore.md。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import tree_ingest  # noqa: E402

SCRIPT_NAME = "biacore_ingest"
SCRIPT_VERSION = "v1.0.0"
SCRIPT_RELEASE_DATE = "2026-12-21"
SCRIPT_OWNER = "TT Lab"

SPEC = tree_ingest.InstrumentSpec(
    script_name=SCRIPT_NAME,
    script_version=SCRIPT_VERSION,
    script_release_date=SCRIPT_RELEASE_DATE,
    script_owner=SCRIPT_OWNER,
    env_prefix="BIACORE",
    default_local_state_dir="/var/lib/biacore-ingest",
    tmp_tag="biacore",
    description="Biacore Stage 1 原始数据采集与校验",
)


def main(argv=None) -> int:
    return tree_ingest.run(SPEC, argv)


if __name__ == "__main__":
    sys.exit(main())
