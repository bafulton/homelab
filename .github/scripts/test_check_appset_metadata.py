import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

import check_appset_metadata as metadata


class PodSecurityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.enterContext(patch.object(metadata, "ROOT", self.root))

    def chart(self, path, **values):
        directory = self.root / "kubernetes" / path
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "values.yaml").write_text(yaml.safe_dump(values))
        return directory

    def test_independent_modes_and_single_shared_owner(self):
        self.chart("infra/agent", namespace="shared", podSecurity={
            "enforce": "privileged", "audit": "restricted", "warn": "baseline",
        })
        self.chart("apps/shared", namespace="shared")
        self.chart("apps/other", podSecurity={"enforce": "privileged"})
        metadata.main()
        self.chart("apps/shared", podSecurity={"audit": "restricted"})
        with self.assertRaisesRegex(SystemExit, "already owns the namespace metadata for shared"):
            metadata.main()

    def test_invalid_policies(self):
        for policy in (None, {}, "privileged", {"warning": "baseline"},
                       {"audit": "typo"}, {"enforce": []}):
            with self.subTest(policy=policy):
                self.chart("apps/example", podSecurity=policy)
                with self.assertRaisesRegex(SystemExit, "podSecurity"):
                    metadata.main()

    def test_conflicting_template(self):
        chart = self.chart("apps/example", podSecurity={"warn": "restricted"})
        (chart / "templates").mkdir()
        (chart / "templates/namespace.yaml").write_text("kind: Namespace\n")
        with self.assertRaisesRegex(SystemExit, "namespace.yaml"):
            metadata.main()

    def test_namespace_annotations(self):
        self.chart("apps/example", podSecurity={"enforce": "privileged"},
                   namespaceAnnotations={"volsync.backube/privileged-movers": "true"})
        metadata.main()
        self.chart("apps/other", namespace="example",
                   namespaceAnnotations={"example.io/key": "value"})
        with self.assertRaisesRegex(SystemExit, "already owns the namespace metadata for example"):
            metadata.main()

    def test_invalid_namespace_annotations(self):
        for annotations in (None, {}, "true", {"example.io/key": True}):
            with self.subTest(annotations=annotations):
                self.chart("apps/example", namespaceAnnotations=annotations)
                with self.assertRaisesRegex(SystemExit, "namespaceAnnotations"):
                    metadata.main()
