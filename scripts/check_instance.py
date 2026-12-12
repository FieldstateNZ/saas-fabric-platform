#!/usr/bin/env python3
"""Checks an instance repository's environments against the instance contract.

    python3 check_instance.py [--root INSTANCE] [--environment NAME ...]

Run it from, or point --root at, the root of an instance repository: one that
consumes these definitions pinned to a tag, or this repository for
Fieldstate's own environments. Without --environment it checks every
directory under environments/ that has a kustomization.yaml and a
config/platform.yaml.

For each environment it builds environments/<environment> and its bootstrap
with kustomize (or `kubectl kustomize`), then fails if:

  1. a Helm-sourced Application names a values file in the instance
     (`$instance/...`) that does not exist. These Applications set
     ignoreMissingValueFiles, so Argo CD silently renders the shared values
     alone; for OpenBao that drops the seal stanza and with it auto-unseal.
     Every one must exist, even if it only says that nothing differs.
  2. a Kustomize-sourced Application syncs a path from the instance that does
     not exist or has no kustomization.yaml;
  3. any of those builds -- the environment, its bootstrap, or a
     Kustomize-sourced Application's path in the instance -- still contains
     PLACEHOLDER: something the source binding should have filled was not.

The definitions are fetched by whatever URLs the instance names, so building
an instance pinned to a tag needs network access to the definitions
repository. Needs Python 3.9+ with PyYAML.

See docs/instances.md, "What an instance gets checked".
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

PLACEHOLDER = "PLACEHOLDER"
INSTANCE_REF = "$instance/"


class BuildError(Exception):
    pass


def kustomize(path: Path) -> tuple[str, list[dict]]:
    """Builds `path`; returns the raw output and its documents."""
    if shutil.which("kustomize"):
        command = ["kustomize", "build", str(path)]
    elif shutil.which("kubectl"):
        command = ["kubectl", "kustomize", str(path)]
    else:
        raise BuildError("neither kustomize nor kubectl is on PATH")
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise BuildError(f"kustomize build {path} failed:\n{result.stderr.strip()}")
    return result.stdout, [d for d in yaml.safe_load_all(result.stdout) if isinstance(d, dict)]


def environments(root: Path) -> list[str]:
    base = root / "environments"
    if not base.is_dir():
        return []
    return sorted(
        child.name
        for child in base.iterdir()
        if (child / "kustomization.yaml").is_file() and (child / "config" / "platform.yaml").is_file()
    )


def instance_binding(root: Path, environment: str) -> tuple[str, str]:
    """(instanceRepoURL, instanceRevision) from the environment's source binding."""
    path = root / "environments" / environment / "source" / "source.yaml"
    for document in yaml.safe_load_all(path.read_text()):
        if isinstance(document, dict) and document.get("metadata", {}).get("name") == "platform-source":
            data = document.get("data") or {}
            return str(data.get("instanceRepoURL", "")), str(data.get("instanceRevision", ""))
    raise BuildError(f"{path}: no platform-source ConfigMap")


def placeholder_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if PLACEHOLDER in line]


def check_environment(root: Path, environment: str, problems: list[str]) -> None:
    def problem(message: str) -> None:
        problems.append(f"{environment}: {message}")

    env = root / "environments" / environment
    try:
        instance_url, instance_revision = instance_binding(root, environment)
    except (BuildError, OSError, yaml.YAMLError) as error:
        problem(str(error))
        return

    documents: list[dict] = []
    for build in (env, env / "bootstrap"):
        if not (build / "kustomization.yaml").is_file():
            problem(f"{build.relative_to(root)} has no kustomization.yaml")
            continue
        try:
            text, built = kustomize(build)
        except BuildError as error:
            problem(str(error))
            continue
        for line in placeholder_lines(text):
            problem(f"{build.relative_to(root)} renders {PLACEHOLDER}: {line}")
        documents.extend(built)

    seen: set[str] = set()
    for document in documents:
        if document.get("kind") != "Application":
            continue
        name = document.get("metadata", {}).get("name", "?")
        if name in seen:
            continue
        seen.add(name)
        spec = document.get("spec") or {}

        # 1. Helm values files read from the instance.
        for source in spec.get("sources") or []:
            for values in ((source.get("helm") or {}).get("valueFiles") or []):
                if not isinstance(values, str) or not values.startswith(INSTANCE_REF):
                    continue
                relative = values[len(INSTANCE_REF):]
                if PLACEHOLDER in relative:
                    continue  # already reported as an unfilled PLACEHOLDER
                if not (root / relative).is_file():
                    problem(
                        f"Application {name} reads {values}, and {relative} does not exist. "
                        "ignoreMissingValueFiles would render the shared values alone; "
                        "add the file, even if it only says nothing differs."
                    )

        # 2 and 3. Kustomize paths synced from the instance.
        source = spec.get("source") or {}
        if source.get("chart") or not source.get("path"):
            continue
        if (source.get("repoURL"), source.get("targetRevision")) != (instance_url, instance_revision):
            continue
        path = str(source["path"])
        if PLACEHOLDER in path:
            continue  # already reported
        if not (root / path / "kustomization.yaml").is_file():
            problem(f"Application {name} syncs {path} from the instance, which has no kustomization.yaml there")
            continue
        # The root Application syncs the environment itself, built above.
        if (root / path).resolve() == env.resolve():
            continue
        try:
            text, _ = kustomize(root / path)
        except BuildError as error:
            problem(f"Application {name}: {error}")
            continue
        for line in placeholder_lines(text):
            problem(f"Application {name}: {path} renders {PLACEHOLDER}: {line}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="instance repository root (default: .)")
    parser.add_argument("--environment", action="append", default=[], help="environment to check (repeatable)")
    arguments = parser.parse_args(argv)

    root = arguments.root.resolve()
    names = arguments.environment or environments(root)
    if not names:
        print(f"{root}: no environments found under environments/", file=sys.stderr)
        return 1

    problems: list[str] = []
    for environment in names:
        check_environment(root, environment, problems)

    for message in problems:
        print(f"FAIL {message}")
    if problems:
        print(f"{len(problems)} problem(s) in {', '.join(names)}")
        return 1
    print(f"ok: {', '.join(names)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
