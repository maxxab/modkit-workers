"""Offline unit controls for CI tooling; never native/service operations."""

import base64
import csv
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def checker():
    path = SCRIPTS / "check_wheel.py"
    assert path.is_file(), "installed-wheel CI checker is missing"
    spec = importlib.util.spec_from_file_location("workers_ci_check_wheel", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def wheel(tmp_path, *, extra=False, bad_record=False, duplicate=False):
    root = tmp_path / "project"
    source = root / "src/modkit_workers"
    source.mkdir(parents=True)
    (source / "__init__.py").write_bytes(b'"""fixture"""\n')
    (root / "LICENSE").write_bytes(b"MIT fixture\n")
    (root / "pyproject.toml").write_text('[project]\ndependencies = ["modkit-events>=0.2,<0.3"]\n')
    info = "modkit_workers-0.1.0.dist-info/"
    payload = {
        "modkit_workers/__init__.py": (source / "__init__.py").read_bytes(),
        info
        + "METADATA": b"Metadata-Version: 2.4\nName: modkit-workers\nVersion: 0.1.0\nRequires-Python: >=3.12\nRequires-Dist: modkit-events<0.3,>=0.2\n",
        info + "WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        info + "licenses/LICENSE": b"MIT fixture\n",
    }
    if extra:
        payload["private.txt"] = b"unexpected"
    rows = []
    for name, raw in payload.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")
        rows.append((name, "sha256=" + ("x" * 43 if bad_record else digest), str(len(raw))))
    rows.append((info + "RECORD", "", ""))
    text = io.StringIO()
    csv.writer(text).writerows(rows)
    payload[info + "RECORD"] = text.getvalue().encode()
    artifact = tmp_path / "modkit_workers-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(artifact, "w") as archive:
        for name, raw in payload.items():
            archive.writestr(name, raw)
        if duplicate:
            with pytest.warns(UserWarning):
                archive.writestr("modkit_workers/__init__.py", b"duplicate")
    return root, artifact


def test_valid_wheel_matches_exact_source(tmp_path):
    root, artifact = wheel(tmp_path)
    assert checker().audit_wheel(root, artifact, "0.1.0")["modkit_workers/__init__.py"]


@pytest.mark.parametrize("mutation", ["extra", "bad_record", "duplicate"])
def test_tampered_wheel_is_rejected(tmp_path, mutation):
    root, artifact = wheel(tmp_path, **{mutation: True})
    with pytest.raises(ValueError):
        checker().audit_wheel(root, artifact, "0.1.0")


def test_source_byte_mismatch_is_rejected(tmp_path):
    root, artifact = wheel(tmp_path)
    (root / "src/modkit_workers/__init__.py").write_bytes(b"changed")
    with pytest.raises(ValueError):
        checker().audit_wheel(root, artifact, "0.1.0")


def test_child_environment_cannot_inherit_checkout_or_service_settings():
    cleaned = checker().clean_environment(
        {
            "PATH": "keep",
            "PYTHONPATH": "checkout",
            "PYTEST_ADDOPTS": "--skip",
            "MODKIT_REDIS_URL": "service",
        }
    )
    assert cleaned["PATH"] == "keep"
    assert "PYTHONPATH" not in cleaned and "MODKIT_REDIS_URL" not in cleaned
    assert "PYTEST_ADDOPTS" not in cleaned
    assert cleaned["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"


@pytest.mark.parametrize(
    "attributes",
    ['tests="0"', 'tests="1" skipped="1"', 'tests="1" errors="1"', 'tests="1" failures="1"'],
)
def test_incomplete_xml_fails(tmp_path, attributes):
    path = tmp_path / "results.xml"
    path.write_text("<testsuites><testsuite " + attributes + "/></testsuites>")
    with pytest.raises(ValueError):
        checker().require_complete_tests(path)


def test_success_xml_passes(tmp_path):
    path = tmp_path / "results.xml"
    path.write_text(
        '<testsuites><testsuite tests="2" errors="0" failures="0" skipped="0"/></testsuites>'
    )
    checker().require_complete_tests(path)


def test_portable_selection_is_explicit_and_preserves_source_oracles():
    module = checker()
    names = {p.name for p in (SCRIPTS.parent / "tests").glob("test_*.py")}
    assert names == set(module.PORTABLE_TESTS) | {"test_migration_resources.py"} | set(
        module.SOURCE_ONLY_TESTS
    )
    assert not (set(module.PORTABLE_TESTS) & set(module.SOURCE_ONLY_TESTS))
    assert module.selected_tests("nt")[-1] == "test_migration_resources.py::Resources"
    assert module.selected_tests("posix")[-1] == "test_migration_resources.py"


def test_workflow_keeps_reviewed_events_commit_and_finite_profiles():
    import json

    root = SCRIPTS.parent
    pin = json.loads((SCRIPTS / "ci_dependency.json").read_text())
    workflow = (root / ".github/workflows/ci.yml").read_text()
    assert "ref: " + pin["commit"] in workflow
    assert "'3.12.3'" in workflow and "'3.13.5'" in workflow
    assert "--expect-profile" in workflow
    assert "contents: read" in workflow
    package = workflow.split("  package:\n", 1)[1].split("  postgres-composition:\n", 1)[0]
    assert "services:" not in package


def test_standards_uses_public_verified_dependency_without_extra_credentials():
    import json

    workflow = (SCRIPTS.parent / ".github/workflows/ci.yml").read_text()
    standards = workflow.split("  standards:\n", 1)[1].split("  package:\n", 1)[0]
    pin = json.loads((SCRIPTS / "ci_dependency.json").read_text())
    assert "repository: maxxab/modkit-events" in standards
    assert "ref: " + pin["commit"] in standards
    assert "git -C .ci-standards rev-parse HEAD" in standards
    assert "python .ci-standards/.development-standards/standards.py check" in standards
    assert "maxxab/development-standards" not in standards
    assert "secrets." not in standards and "token:" not in standards


def mode_wheel(artifact, kind):
    with zipfile.ZipFile(artifact) as archive:
        entries = [(entry, archive.read(entry)) for entry in archive.infolist()]
    with zipfile.ZipFile(artifact, "w") as archive:
        for entry, raw in entries:
            if entry.filename == "modkit_workers/__init__.py":
                entry.create_system = 3
                entry.external_attr = (kind | 0o600) << 16
            archive.writestr(entry, raw)


@pytest.mark.parametrize("kind", [0o010000, 0o020000, 0o060000, 0o120000, 0o140000])
def test_nonregular_member_modes_are_rejected(tmp_path, kind):
    root, artifact = wheel(tmp_path)
    mode_wheel(artifact, kind)
    with pytest.raises(ValueError, match="nonregular wheel member"):
        checker().audit_wheel(root, artifact, "0.1.0")


@pytest.mark.parametrize("kind", [0, 0o100000])
def test_regular_and_unspecified_member_modes_are_supported(tmp_path, kind):
    root, artifact = wheel(tmp_path)
    mode_wheel(artifact, kind)
    checker().audit_wheel(root, artifact, "0.1.0")


@pytest.fixture
def dependency_checkout(tmp_path, monkeypatch):
    """Use a real, isolated local Git repository, not an assumed status response."""
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(
        "workers_ci_check_source", SCRIPTS / "check_source.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root, events = tmp_path / "workers", tmp_path / "events"
    sql = events / "src/modkit_events/persistence/sql"
    sql.mkdir(parents=True)
    digest = "a" * 64
    (sql / "manifest.json").write_text(json.dumps({"migrations": [{"migration_digest": digest}]}))
    (events / ".gitignore").write_text("dist/\n__pycache__/\n")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(events), *args], text=True).strip()

    git("init", "--quiet")
    git("add", ".gitignore", "src")
    git(
        "-c",
        "user.name=CI fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "--quiet",
        "-m",
        "test: create dependency fixture",
    )
    pin = {"commit": git("rev-parse", "HEAD"), "migration_digest": digest, "version": "0.2.0"}
    (root / "scripts").mkdir(parents=True)
    (root / "scripts/ci_dependency.json").write_text(json.dumps(pin))
    own = root / "src/modkit_workers/persistence/sql"
    own.mkdir(parents=True)
    (own / "manifest.json").write_text(
        json.dumps(
            {
                "migrations": [
                    {
                        "depends_on": [
                            {"component": "events", "version": 1, "migration_digest": digest}
                        ]
                    }
                ]
            }
        )
    )
    return module, root, events, pin, git


def test_clean_pinned_dependency_allows_ignored_build_and_cache_files(dependency_checkout):
    module, root, events, pin, _ = dependency_checkout
    assert module.verify_dependency(root, events) == pin
    for name in ("dist/built.whl", "src/modkit_events/__pycache__/cached.pyc"):
        path = events / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"generated fixture")
    assert module.verify_dependency(root, events) == pin


@pytest.mark.parametrize("change", ["untracked", "staged", "modified"])
def test_pinned_dependency_rejects_local_source_changes(dependency_checkout, change):
    module, root, events, _, git = dependency_checkout
    if change == "modified":
        path = events / "src/modkit_events/persistence/sql/manifest.json"
        path.write_text(path.read_text() + "\n")
    else:
        path = events / "src/modkit_events/unreviewed.py"
        path.write_text("VALUE = 1\n")
        if change == "staged":
            git("add", str(path))
    with pytest.raises(ValueError, match="dirty"):
        module.verify_dependency(root, events)


def test_first_push_validates_every_commit_since_reviewed_history_adoption():
    workflow = (SCRIPTS.parent / ".github/workflows/ci.yml").read_text()
    assert "BASE=e960986c160ca639406188cca46d56c4d1a715b2" in workflow
    assert 'standards.py check --base "$BASE" --head "$HEAD"' in workflow


def test_native_extra_selects_the_verified_events_driver():
    import tomllib

    from packaging.requirements import Requirement

    config = tomllib.loads((SCRIPTS.parent / "pyproject.toml").read_text())
    dependencies = config["project"]["optional-dependencies"]["native"]
    assert [Requirement(item) for item in dependencies] == [
        Requirement("modkit-events[native]>=0.2.1,<0.3")
    ]


def test_publishing_verifies_archives_before_using_a_separate_trusted_job():
    workflow = (SCRIPTS.parent / ".github/workflows/release.yml").read_text()
    assert "workflow_dispatch:" in workflow
    verify, publish = workflow.split("  publish:\n")
    assert "github.ref == 'refs/heads/main'" in verify
    assert "runs-on: ubuntu-22.04" in verify
    assert "RELEASE_TAG: v0.1.1" in verify
    assert "RELEASE_SHA: f562a5a6260c6dd5e33f2a266fe72b6d6998d1de" in verify
    assert "ref: ${{ env.RELEASE_SHA }}" in verify
    assert 'git rev-parse "refs/tags/$RELEASE_TAG^{commit}"' in verify
    assert '--commit "$RELEASE_SHA" --event push --branch main' in verify
    assert 'gh release download "$RELEASE_TAG"' in verify
    assert "$GITHUB_REF_NAME" not in verify
    assert "id-token: write" not in verify and "id-token: write" in publish
    assert "git merge-base --is-ancestor" in verify
    assert "gh run list --workflow ci.yml" in verify
    assert "gh release download" in verify
    assert "cmp release-dist/*.tar.gz source-check/*.tar.gz" in verify
    assert "cmp release-dist/*.whl rebuilt/*.whl" in verify
    assert "check_wheel.py" in verify
    assert "environment: pypi" in publish and "needs: verify" in publish
    assert "actions/checkout" not in publish and "pip install" not in publish
    assert "digest-mismatch: error" in publish and "skip-existing: false" in publish
    assert "pypa/gh-action-pypi-publish@" in publish
    for name in ("wheel_sha256", "sdist_sha256"):
        assert "inputs." + name in verify and "inputs." + name in publish


def test_release_pair_matches_checkers_and_publisher():
    import tomllib

    from packaging.requirements import Requirement

    root = SCRIPTS.parent
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    worker = project["version"]
    event = json.loads((SCRIPTS / "ci_dependency.json").read_text())["version"]
    dependencies = [*project["dependencies"]]
    for extra in project["optional-dependencies"].values():
        dependencies.extend(extra)
    for dependency in map(Requirement, dependencies):
        if dependency.name == "modkit-events":
            assert event in dependency.specifier
            assert "0.2.0" not in dependency.specifier
    for filename in ("check_installation.py", "check_postgres.py", "check_wheel.py"):
        assert f'"{worker}"' in (SCRIPTS / filename).read_text()
    assert f'"{event}"' in (SCRIPTS / "check_postgres.py").read_text()
    workflow = (root / ".github/workflows/release.yml").read_text()
    assert f"modkit_workers-{worker}-py3-none-any.whl" in workflow
    assert f"modkit_workers-{worker}.tar.gz" in workflow
