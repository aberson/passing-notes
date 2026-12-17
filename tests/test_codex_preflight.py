"""Launch evidence must not turn missing configuration into a permissions claim."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "codex_preflight",
    Path(__file__).resolve().parents[1] / "skills/lane-open/scripts/codex-preflight.py",
)
assert spec is not None and spec.loader is not None
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)
summarize = preflight.summarize
read_config = preflight.read_config


def test_unknown_defaults_and_parent_trust_are_not_assumed(tmp_path: Path) -> None:
    cwd = tmp_path / "repo"
    result = summarize({"projects": {str(tmp_path): {"trust_level": "trusted"}}}, cwd, cwd)
    assert result["workspace_trust"] == "unknown"
    assert result["sandbox_mode"] == "host-default (unverified)"
    assert result["runtime_write_verified"] is False


def test_report_keeps_modes_distinct_and_excludes_unrelated_config(tmp_path: Path) -> None:
    result = summarize(
        {
            "projects": {str(tmp_path): {"trust_level": "trusted"}},
            "sandbox_mode": "workspace-write",
            "approval_policy": "on-request",
            "approvals_reviewer": "auto_review",
            "project_doc_max_bytes": 131072,
            "sandbox_workspace_write": {"writable_roots": [str(tmp_path / "store")]},
            "mcp_servers": {"private": {"secret": "synthetic-secret"}},
        },
        tmp_path,
        tmp_path,
    )
    assert result["workspace_trust"] == "trusted"
    assert result["approval_policy"] == "on-request"
    assert result["approvals_reviewer"] == "auto_review"
    assert result["project_doc_max_bytes"] == 131072
    assert "synthetic-secret" not in str(result)
    assert result["writable_roots"] == [str(tmp_path / "store")]


def test_read_config_transports_process_overrides_to_app_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_server = tmp_path / "app-server"
    fake_server.write_text(
        """import json, sys
from pathlib import Path
Path('argv.json').write_text(json.dumps(sys.argv[1:]), encoding='utf-8')
for line in sys.stdin:
    request = json.loads(line)
    if 'id' not in request:
        continue
    result = {} if request['method'] == 'initialize' else {'config': {
        'sandbox_mode': 'workspace-write',
        'approval_policy': 'never',
        'project_doc_max_bytes': 131072,
        'sandbox_workspace_write': {'writable_roots': ['synthetic-store', 'synthetic-git']},
    }}
    print(json.dumps({'id': request['id'], 'result': result}), flush=True)
""",
        encoding="utf-8",
    )
    monkeypatch.setattr(preflight.shutil, "which", lambda name: sys.executable)
    overrides = [
        "sandbox_mode=workspace-write",
        "approval_policy=never",
        "project_doc_max_bytes=131072",
        "sandbox_workspace_write.writable_roots=['synthetic-store','synthetic-git']",
    ]
    config = read_config(tmp_path, overrides)
    assert config["approval_policy"] == "never"
    assert config["project_doc_max_bytes"] == 131072
    assert config["sandbox_workspace_write"]["writable_roots"] == [
        "synthetic-store",
        "synthetic-git",
    ]
    argv = json.loads((tmp_path / "argv.json").read_text(encoding="utf-8"))
    assert argv[:2] == ["--listen", "stdio://"]
    assert [argv[index + 1] for index, value in enumerate(argv) if value == "-c"] == overrides
