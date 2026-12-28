"""確認 Collector package 真的被安裝（PR #1）。

import 成功不能只靠工作目錄或 editable path。完整 JSON Schema validator 不在這張 PR。
"""

from importlib.metadata import metadata
from importlib.resources import files

import agent_meter
from agent_meter.schema_resources import PACKAGED_SCHEMA_NAMES, read_schema_text


def test_package_is_importable_with_distribution_metadata() -> None:
    assert agent_meter.__version__ == "0.1.0"

    dist = metadata("agent-meter")
    assert dist["Name"] == "agent-meter"
    assert dist["Version"] == "0.1.0"
    assert files("agent_meter").joinpath("py.typed").is_file()
    assert files("agent_meter").joinpath("assets", "index.html").is_file()
    for name in PACKAGED_SCHEMA_NAMES:
        assert "schema_version" in read_schema_text(name) or "$id" in read_schema_text(name)
