#!/usr/bin/env python3
"""Regression tests for what makes this repository consumable by another
organisation's instance: the source binding and the preview-image policy.

    python3 -m unittest discover -s scripts -p 'test_*.py'

The source-binding cases build real kustomizations, so they need `kustomize`
or `kubectl` on PATH (CI installs kustomize) and skip without one. They use no
network: the "external instance" is built from this checkout by local path,
the way a consumer builds it from a release tag by URL. The preview-policy
cases are synthetic rendered output in a temporary directory.

See docs/instances.md and docs/releases.md#preview-images.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import check  # noqa: E402  (after the path insert, deliberately)
import check_instance  # noqa: E402

REPOSITORY = SCRIPTS.parent
FIELDSTATE = "https://github.com/FieldstateNZ/saas-fabric-platform.git"


def kustomize(path: Path) -> list[dict]:
    exe = ["kustomize", "build"] if shutil.which("kustomize") else ["kubectl", "kustomize"]
    result = subprocess.run(exe + [str(path)], capture_output=True, text=True, check=True)
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def have_kustomize() -> bool:
    return bool(shutil.which("kustomize") or shutil.which("kubectl"))


def repositories(documents: list[dict]) -> list[tuple[str, str, str]]:
    """(resource, repoURL, targetRevision) for every Git source rendered."""
    found = []
    for document in documents:
        if document.get("kind") != "Application":
            continue
        spec = document["spec"]
        for source in [spec.get("source")] + list(spec.get("sources") or []):
            if source and not source.get("chart"):
                found.append((document["metadata"]["name"], source["repoURL"], source["targetRevision"]))
    return found


@unittest.skipUnless(have_kustomize(), "needs kustomize or kubectl")
class FieldstateEnvironments(unittest.TestCase):
    """LucentRoot and production are bound to this repository, as before."""

    EXPECTED = {"lucentroot": "main", "production": "production"}

    def test_every_source_is_this_repository_at_the_environment_ref(self) -> None:
        for environment, ref in self.EXPECTED.items():
            for build in ("", "bootstrap"):
                documents = kustomize(REPOSITORY / "environments" / environment / build)
                found = repositories(documents)
                self.assertTrue(found, f"{environment}/{build}: no Git sources rendered")
                for name, url, revision in found:
                    self.assertEqual((url, revision), (FIELDSTATE, ref), f"{environment}/{build}: {name}")
                for document in documents:
                    if document.get("kind") == "AppProject":
                        self.assertEqual(document["spec"]["sourceRepos"].count(FIELDSTATE), 1)

    def test_no_placeholder_and_no_binding_reaches_the_cluster(self) -> None:
        for environment in self.EXPECTED:
            for build in ("", "bootstrap"):
                documents = kustomize(REPOSITORY / "environments" / environment / build)
                self.assertNotIn("PLACEHOLDER", yaml.safe_dump_all(documents), f"{environment}/{build}")
                names = {d["metadata"]["name"] for d in documents if d.get("kind") == "ConfigMap"}
                self.assertNotIn("platform-source", names, f"{environment}/{build}")

    def test_environment_values_are_read_from_the_instance(self) -> None:
        for environment in self.EXPECTED:
            for document in kustomize(REPOSITORY / "environments" / environment):
                if document.get("kind") != "Application" or "sources" not in document["spec"]:
                    continue
                sources = document["spec"]["sources"]
                self.assertEqual([s.get("ref") for s in sources[1:]], ["platform", "instance"])
                values = sources[0]["helm"]["valueFiles"]
                self.assertTrue(values[0].startswith("$platform/applications/"), values)
                self.assertTrue(values[1].startswith(f"$instance/environments/{environment}/config/"), values)


def write_external_instance(root: Path, definitions_url: str, instance_url: str) -> Path:
    """Writes an instance repository's dev environment under `root`, consuming
    this checkout's definitions by relative path; returns the environment."""
    env = root / "environments" / "dev"
    for directory in ("config", "source", "bootstrap"):
        (env / directory).mkdir(parents=True)
    (env / "config" / "kustomization.yaml").write_text("resources:\n  - platform.yaml\n")
    (env / "config" / "platform.yaml").write_text(textwrap.dedent("""\
        apiVersion: v1
        kind: ConfigMap
        metadata:
          name: platform-environment
          namespace: argocd
        data:
          environment: dev
          previewImages: allowed
        """))
    (env / "source" / "kustomization.yaml").write_text("resources:\n  - source.yaml\n")
    (env / "source" / "source.yaml").write_text(textwrap.dedent(f"""\
        apiVersion: v1
        kind: ConfigMap
        metadata:
          name: platform-source
          annotations:
            config.kubernetes.io/local-config: "true"
        data:
          definitionsRepoURL: {definitions_url}
          definitionsRevision: v9.9.9
          instanceRepoURL: {instance_url}
          instanceRevision: main
        """))
    # A consumer names these by URL at a release tag; here, by a
    # relative path (kustomize refuses an absolute one).
    definitions = os.path.relpath(REPOSITORY, env)
    components = [
        f"{definitions}/environments/components/environment-config",
        f"{definitions}/environments/components/source",
        f"{definitions}/environments/components/instance-repository",
    ]
    (env / "kustomization.yaml").write_text(yaml.safe_dump({
        "namespace": "argocd",
        "resources": ["config", "source", f"{definitions}/argocd/projects",
                      f"{definitions}/applications/core"],
        "components": components,
    }))
    (env / "bootstrap" / "kustomization.yaml").write_text(yaml.safe_dump({
        "namespace": "argocd",
        "resources": [f"../{definitions}/bootstrap", "../config", "../source"],
        "components": [f"../{definitions}/bootstrap/components/environment-config"]
        + [f"../{component}" for component in components[1:]],
    }))
    return env


@unittest.skipUnless(have_kustomize(), "needs kustomize or kubectl")
class ExternalInstance(unittest.TestCase):
    """An instance in another repository, consuming these definitions."""

    DEFINITIONS = "https://example.invalid/definitions.git"
    INSTANCE = "https://example.invalid/instance.git"

    def build(self) -> tuple[list[dict], list[dict]]:
        with tempfile.TemporaryDirectory() as temporary:
            env = write_external_instance(Path(temporary), self.DEFINITIONS, self.INSTANCE)
            return kustomize(env), kustomize(env / "bootstrap")

    def test_definitions_and_instance_are_bound_separately(self) -> None:
        platform, bootstrap = self.build()
        for name, url, revision in repositories(bootstrap):
            self.assertEqual((name, url, revision), ("platform-root", self.INSTANCE, "main"))
        for document in platform:
            if document.get("kind") != "Application":
                continue
            spec = document["spec"]
            if "source" in spec:
                self.assertEqual((spec["source"]["repoURL"], spec["source"]["targetRevision"]),
                                 (self.INSTANCE, "main"), document["metadata"]["name"])
                self.assertTrue(spec["source"]["path"].endswith("/overlays/dev"))
            else:
                platform_ref, instance_ref = spec["sources"][1], spec["sources"][2]
                self.assertEqual((platform_ref["repoURL"], platform_ref["targetRevision"]),
                                 (self.DEFINITIONS, "v9.9.9"))
                self.assertEqual((instance_ref["repoURL"], instance_ref["targetRevision"]), (self.INSTANCE, "main"))

    def test_projects_permit_both_repositories_once(self) -> None:
        platform, bootstrap = self.build()
        for document in platform + bootstrap:
            if document.get("kind") == "AppProject":
                self.assertEqual(document["spec"]["sourceRepos"][:2], [self.INSTANCE, self.DEFINITIONS])
                self.assertNotIn("PLACEHOLDER", document["spec"]["sourceRepos"])


@unittest.skipUnless(have_kustomize(), "needs kustomize or kubectl")
class InstanceCheck(unittest.TestCase):
    """scripts/check_instance.py, run as an instance repository runs it."""

    INSTANCE = "https://example.invalid/instance.git"
    HELM = ("cloudnative-pg", "envoy-gateway", "external-secrets", "keycloak", "observability", "openbao")
    KUSTOMIZE = ("keycloak-credentials", "keycloak-database", "platform-gateway", "secret-store",
                 "saas-fabric", "saas-fabric-control-plane")

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        env = write_external_instance(self.root, "https://example.invalid/definitions.git", self.INSTANCE)
        for name in self.HELM:
            (env / "config" / f"{name}.yaml").write_text("{}\n")
        for name in self.KUSTOMIZE:
            overlay = self.root / "applications" / "core" / name / "overlays" / "dev"
            overlay.mkdir(parents=True)
            base = os.path.relpath(REPOSITORY / "applications" / "core" / name / "base", overlay)
            kustomization: dict = {"resources": [base]}
            if name == "saas-fabric-control-plane":
                # The base's control-plane.toml is all PLACEHOLDER; an instance
                # replaces it, as workspec-io/platform's dev overlay does.
                (overlay / "control-plane.toml").write_text('public_base_url = "https://fabric.example.invalid"\n')
                kustomization["configMapGenerator"] = [{
                    "name": "saas-fabric-control-plane-config", "behavior": "replace",
                    "files": ["control-plane.toml"]}]
            (overlay / "kustomization.yaml").write_text(yaml.safe_dump(kustomization))

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def problems(self) -> list[str]:
        problems: list[str] = []
        check_instance.check_environment(self.root, "dev", problems)
        return problems

    def test_a_complete_instance_passes(self) -> None:
        self.assertEqual(self.problems(), [])
        self.assertEqual(check_instance.environments(self.root), ["dev"])

    def test_a_missing_helm_values_file_fails(self) -> None:
        (self.root / "environments" / "dev" / "config" / "openbao.yaml").unlink()
        problems = self.problems()
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("environments/dev/config/openbao.yaml does not exist", problems[0])

    def test_a_missing_kustomize_overlay_fails(self) -> None:
        shutil.rmtree(self.root / "applications" / "core" / "secret-store")
        problems = self.problems()
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("applications/core/secret-store/overlays/dev", problems[0])

    def test_a_placeholder_left_by_an_overlay_fails(self) -> None:
        overlay = self.root / "applications" / "core" / "saas-fabric-control-plane" / "overlays" / "dev"
        base = os.path.relpath(REPOSITORY / "applications" / "core" / "saas-fabric-control-plane" / "base", overlay)
        (overlay / "kustomization.yaml").write_text(yaml.safe_dump({"resources": [base]}))
        problems = self.problems()
        self.assertTrue(problems)
        self.assertTrue(all("saas-fabric-control-plane" in p and "PLACEHOLDER" in p for p in problems), problems)

    def test_an_unfilled_binding_fails(self) -> None:
        # Without the source component nothing fills repoURL/targetRevision.
        env = self.root / "environments" / "dev"
        document = yaml.safe_load((env / "kustomization.yaml").read_text())
        document["components"] = [c for c in document["components"] if not c.endswith("/source")]
        (env / "kustomization.yaml").write_text(yaml.safe_dump(document))
        problems = self.problems()
        self.assertTrue(any("environments/dev renders PLACEHOLDER" in p for p in problems), problems)

    def test_lucentroot_passes(self) -> None:
        problems: list[str] = []
        check_instance.check_environment(REPOSITORY, "lucentroot", problems)
        self.assertEqual(problems, [])


class PreviewImagePolicy(unittest.TestCase):
    """Whether previews may run is declared by each environment, not inferred."""

    def setUp(self) -> None:
        self.saved = check.ENVIRONMENTS
        check.ENVIRONMENTS = ("dev", "prod")
        check._DOCUMENTS.clear()

    def tearDown(self) -> None:
        check.ENVIRONMENTS = self.saved
        check._DOCUMENTS.clear()

    def problems(self, policies: dict, deployed: dict, version: str, channel: str) -> list[str]:
        with tempfile.TemporaryDirectory() as temporary:
            root, render = Path(temporary) / "repo", Path(temporary) / "render"
            overlay = root / "applications" / "core" / "app" / "overlays" / "dev"
            overlay.mkdir(parents=True)
            (overlay / "kustomization.yaml").write_text(
                "images:\n  - name: ghcr.io/example/app\n    newTag: x\n")
            (root / "environments" / "dev").mkdir(parents=True)
            (root / "environments" / "dev" / "components.yaml").write_text(yaml.safe_dump({
                "schemaVersion": 2, "environment": "dev", "managedRoots": ["applications/"],
                "components": {"app": {
                    "artifact": {"type": "oci", "sourceRevision": "abc",
                                 "images": {"runtime": {"repository": "ghcr.io/example/app",
                                                        "digest": "sha256:1"}}},
                    "channel": channel, "update": "automatic", "desired": {"version": version},
                    "pinnedIn": [{"renderer": "kustomize-image", "image": "runtime",
                                  "path": "applications/core/app/overlays/dev/kustomization.yaml"}],
                }},
            }))
            for environment in ("dev", "prod"):
                (render / environment / "applications").mkdir(parents=True)
                data = {"environment": environment}
                if policies.get(environment) is not None:
                    data["previewImages"] = policies[environment]
                (render / environment / "platform.yaml").write_text(yaml.safe_dump({
                    "apiVersion": "v1", "kind": "ConfigMap",
                    "metadata": {"name": "platform-environment"}, "data": data}))
                (render / environment / "applications" / "app.yaml").write_text(yaml.safe_dump({
                    "apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "app"},
                    "spec": {"template": {"spec": {"containers": [
                        {"name": "app", "image": f"ghcr.io/example/app:{deployed[environment]}@sha256:1"}]}}}}))
            problems: list[str] = []
            check.check_environment_contract(render, problems)
            check.check_components_match_what_deploys(root, render, problems)
            return problems

    def test_a_preview_where_allowed_passes(self) -> None:
        self.assertEqual(self.problems({"dev": "allowed", "prod": "refused"},
                                       {"dev": "1.0.0-preview.1", "prod": "0.9.0"},
                                       "1.0.0-preview.1", "preview"), [])

    def test_a_preview_rendered_where_refused_fails(self) -> None:
        problems = self.problems({"dev": "allowed", "prod": "refused"},
                                 {"dev": "1.0.0-preview.1", "prod": "1.0.0-preview.1"},
                                 "1.0.0-preview.1", "preview")
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("prod/app.yaml", problems[0])

    def test_another_environment_that_allows_previews_may_run_one(self) -> None:
        self.assertEqual(self.problems({"dev": "allowed", "prod": "allowed"},
                                       {"dev": "1.0.0-preview.1", "prod": "1.0.0-preview.2"},
                                       "1.0.0-preview.1", "preview"), [])

    def test_a_preview_asked_for_where_refused_fails(self) -> None:
        problems = self.problems({"dev": "refused", "prod": "refused"},
                                 {"dev": "1.0.0-preview.1", "prod": "0.9.0"},
                                 "1.0.0-preview.1", "preview")
        self.assertTrue(any("declares previewImages: refused" in p and "components.yaml" in p for p in problems),
                        problems)

    def test_a_preview_channel_where_refused_fails_even_on_a_release(self) -> None:
        problems = self.problems({"dev": "refused", "prod": "refused"},
                                 {"dev": "1.0.0", "prod": "0.9.0"}, "1.0.0", "preview")
        self.assertEqual(len(problems), 1, problems)

    def test_an_undeclared_policy_is_refused(self) -> None:
        problems = self.problems({"dev": "allowed"}, {"dev": "1.0.0", "prod": "0.9.0"}, "1.0.0", "stable")
        self.assertTrue(any("previewImages is None" in p for p in problems), problems)


if __name__ == "__main__":
    unittest.main()
