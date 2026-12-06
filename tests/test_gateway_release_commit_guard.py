"""The Registry publish binds to a signed gateway release commit on main."""

import runpy
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GUARD = runpy.run_path(str(ROOT / "scripts/check_gateway_release_commit.py"))
GuardError = GUARD["GuardError"]
WORKFLOW = ROOT / ".github/workflows/trade-safety-gateway-mcp-registry.yml"

DOCKERIGNORE = "**\n!src/\n!src/**\n!integrations/\n!integrations/**\n"
GATEWAY_WORKFLOW = (
    "name: Trade Safety Gateway Container\n\n"
    "on:\n"
    "  pull_request:\n"
    "    paths:\n"
    '      - ".github/workflows/gateway-container.yml"\n'
    '      - "integrations/trade-safety-gateway/**"\n'
    '      - "VERSION"\n'
    "  push:\n"
    "    tags:\n"
    '      - "trade-safety-gateway-v[0-9]*"\n'
)


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(repo, message, files):
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    git(repo, "add", "--all")
    git(repo, "commit", "--quiet", "--message", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    if shutil.which("git") is None:
        pytest.skip("git binary not available in this environment")
    git(tmp_path, "init", "--quiet", "--initial-branch=main")
    git(tmp_path, "config", "user.email", "ci@example.invalid")
    git(tmp_path, "config", "user.name", "ci")
    git(tmp_path, "config", "commit.gpgsign", "false")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def base(repo):
    return commit(
        repo,
        "base",
        {
            ".dockerignore": DOCKERIGNORE,
            ".github/workflows/gateway-container.yml": GATEWAY_WORKFLOW,
            "VERSION": "0.20.1\n",
            "src/core.py": "CORE = 1\n",
            "integrations/trade-safety-gateway/app.py": "APP = 1\n",
            "docs/unrelated.md": "notes\n",
        },
    )


def test_merge_commit_carrying_the_release_is_accepted(repo):
    base(repo)
    git(repo, "switch", "--quiet", "--create", "release")
    release = commit(
        repo, "release", {"integrations/trade-safety-gateway/app.py": "APP = 2\n"}
    )
    git(repo, "switch", "--quiet", "main")
    git(repo, "merge", "--quiet", "--no-ff", "--no-edit", "release")
    main = git(repo, "rev-parse", "HEAD")
    assert main != release
    paths = GUARD["check"](release, main)
    assert "integrations" in paths
    assert "VERSION" in paths
    assert ".dockerignore" in paths


def test_unrelated_change_after_release_is_accepted(repo):
    release = base(repo)
    main = commit(repo, "outside the gateway", {"tests/other.py": "X = 1\n"})
    GUARD["check"](release, main)


@pytest.mark.parametrize(
    "changed",
    [
        "integrations/trade-safety-gateway/app.py",
        "src/core.py",
        "VERSION",
        ".dockerignore",
        ".github/workflows/gateway-container.yml",
        "integrations/another/new.py",
    ],
)
def test_any_gateway_source_change_after_release_is_refused(repo, changed):
    release = base(repo)
    content = DOCKERIGNORE + "# edited\n" if changed == ".dockerignore" else "new\n"
    if changed.endswith("gateway-container.yml"):
        content = GATEWAY_WORKFLOW + "# edited\n"
    main = commit(repo, "gateway change", {changed: content})
    with pytest.raises(GuardError, match="gateway source changed"):
        GUARD["check"](release, main)


def test_release_commit_that_is_not_on_main_is_refused(repo):
    base(repo)
    git(repo, "switch", "--quiet", "--create", "side")
    side = commit(repo, "side", {"tests/side.py": "S = 1\n"})
    git(repo, "switch", "--quiet", "main")
    main = commit(repo, "main", {"tests/main.py": "M = 1\n"})
    with pytest.raises(GuardError, match="not an ancestor"):
        GUARD["check"](side, main)


def test_descendant_of_main_is_refused(repo):
    main = base(repo)
    later = commit(repo, "later", {"tests/later.py": "L = 1\n"})
    with pytest.raises(GuardError, match="not an ancestor"):
        GUARD["check"](later, main)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "2CAA0C0B4177693870775FAE5861613DE8A7B034",
        "2caa0c0b",
        "2caa0c0b4177693870775fae5861613de8a7b034\n",
        "2caa0c0b4177693870775fae5861613de8a7b034 --help",
        "HEAD",
        "main",
        "-" + "a" * 39,
    ],
)
def test_release_commit_must_be_forty_lowercase_hex(value):
    with pytest.raises(GuardError, match="40 lowercase hex"):
        GUARD["check"](value, "a" * 40)
    with pytest.raises(GuardError, match="40 lowercase hex"):
        GUARD["check"]("a" * 40, value)


def test_unknown_commit_is_refused(repo):
    main = base(repo)
    with pytest.raises(GuardError, match="not present"):
        GUARD["check"]("0" * 40, main)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "# only a comment\n",
        "!src/\n",
        "src/\n**\n!src/\n",
        "**\n!src/*.py\n",
        "**\n!/src/\n",
        "**\n!../outside/\n",
        "**\n!src/[a-z]/\n",
    ],
)
def test_unrecognised_dockerignore_fails_closed(text):
    with pytest.raises(GuardError):
        GUARD["dockerignore_paths"](text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "on:\n  push:\n    tags:\n      - v1\n",
        "on:\n  pull_request:\n    branches:\n      - main\n",
        "on:\n  pull_request:\n    paths:\n  push:\n",
        'on:\n  pull_request:\n    paths:\n      - "src/*.py"\n',
    ],
)
def test_unrecognised_gateway_path_filter_fails_closed(text):
    with pytest.raises(GuardError):
        GUARD["workflow_paths"](text)


def test_repository_declares_a_non_empty_gateway_source_list():
    dockerignore = GUARD["dockerignore_paths"](
        (ROOT / ".dockerignore").read_text(encoding="utf-8")
    )
    workflow = GUARD["workflow_paths"](
        (ROOT / ".github/workflows/gateway-container.yml").read_text(encoding="utf-8")
    )
    assert {"src", "integrations", "protocol", "pyproject.toml"} <= set(dockerignore)
    assert {"integrations/trade-safety-gateway", "uv.lock", "VERSION"} <= set(workflow)


def test_registry_workflow_takes_release_commit_through_env_only():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert "gateway_release_commit:" in workflow
    expressions = [
        line.strip()
        for line in workflow.splitlines()
        if "${{" in line and "inputs." in line
    ]
    assert expressions == [
        "RELEASE_COMMIT: ${{ inputs.gateway_release_commit }}",
        "EXPECTED_REVISION: ${{ inputs.gateway_release_commit }}",
        "IMAGE_DIGEST: ${{ inputs.gateway_image_digest }}",
        "RELEASE_COMMIT: ${{ inputs.gateway_release_commit }}",
    ]
    assert "${{ github.sha }}" not in workflow


def test_registry_workflow_keeps_every_publish_guard():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    for token in (
        'test "$GITHUB_REF" = refs/heads/main',
        'assert branch["protected"] is True',
        'assert branch["commit"]["sha"] == expected',
        "fetch-depth: 0",
        '[[ "$RELEASE_COMMIT" =~ ^[0-9a-f]{40}$ ]]',
        'test "$(git rev-parse HEAD)" = "$GITHUB_SHA"',
        'verify-commit --raw "$RELEASE_COMMIT"',
        'git merge-base --is-ancestor "$RELEASE_COMMIT" "$GITHUB_SHA"',
        "python3 scripts/check_gateway_release_commit.py",
        'assert health["source_revision"] == expected_revision',
        'assert capabilities["source_revision"] == expected_revision',
        'assert health["can_execute"] is False',
        '[[ "$IMAGE_DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]]',
        '--signer-workflow "$GITHUB_REPOSITORY/.github/workflows/'
        'gateway-container.yml"',
        '--source-digest "$RELEASE_COMMIT"',
        '["org.opencontainers.image.revision"] == os.environ["RELEASE_COMMIT"]',
        'metadata["sourceRevision"] = os.environ["RELEASE_COMMIT"]',
        "a06c9096dcb9727c13555b6be26c7effa707b01f06a4c561ba7a3635443cf2cc",
        "Require official Registry convergence",
    ):
        assert token in workflow, token
    guard = workflow.index("Require the signed gateway release commit")
    assert workflow.index("Require current protected main") < guard
    assert guard < workflow.index("Prove the exact public read-only gateway")
    assert guard < workflow.index("./mcp-publisher login github-oidc")
