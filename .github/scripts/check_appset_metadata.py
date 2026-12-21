"""Validate repository metadata consumed by the Argo CD ApplicationSets."""

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
SYNC_OPTIONS = {"autoSync", "serverSideApply", "prune", "selfHeal"}
POD_SECURITY_MODES = {"enforce", "audit", "warn"}
POD_SECURITY_LEVELS = {"privileged", "baseline", "restricted"}


def main() -> None:
    errors = []
    owners = {}
    for area in ("infra", "apps"):
        for path in sorted((ROOT / "kubernetes" / area).glob("*/values.yaml")):
            values = yaml.safe_load(path.read_text())
            if not isinstance(values, dict):
                errors.append(f"{path.relative_to(ROOT)}: values must be a mapping")
                continue
            source = path.relative_to(ROOT)
            if "podSecurity" in values or "namespaceAnnotations" in values:
                template = path.parent / "templates" / "namespace.yaml"
                if template.exists():
                    errors.append(
                        f"{template.relative_to(ROOT)}: a Namespace manifest overrides the generated namespace metadata"
                    )
                namespace = values.get("namespace") or path.parent.name
                if namespace in owners:
                    errors.append(
                        f"{source}: {owners[namespace]} already owns the namespace metadata for {namespace}"
                    )
                owners[namespace] = source
            if "namespaceAnnotations" in values:
                annotations = values["namespaceAnnotations"]
                if not isinstance(annotations, dict) or not annotations:
                    errors.append(f"{source}: namespaceAnnotations must be a nonempty mapping")
                elif not all(isinstance(key, str) and isinstance(value, str) for key, value in annotations.items()):
                    errors.append(f"{source}: namespaceAnnotations keys and values must be strings")
            if "podSecurity" in values:
                security = values["podSecurity"]
                if not isinstance(security, dict) or not security:
                    errors.append(f"{source}: podSecurity must be a nonempty mapping")
                else:
                    for mode, level in security.items():
                        if mode not in POD_SECURITY_MODES:
                            errors.append(f"{source}: unknown podSecurity mode {mode}")
                        if not isinstance(level, str) or level not in POD_SECURITY_LEVELS:
                            errors.append(
                                f"{source}: podSecurity.{mode} must be one of {sorted(POD_SECURITY_LEVELS)}"
                            )
            if "serverSideApply" in values:
                errors.append(
                    f"{path.relative_to(ROOT)}: put serverSideApply under syncPolicy"
                )
            policy = values.get("syncPolicy", {})
            if not isinstance(policy, dict):
                errors.append(f"{path.relative_to(ROOT)}: syncPolicy must be a mapping")
                continue
            for key, value in policy.items():
                if key not in SYNC_OPTIONS:
                    errors.append(
                        f"{path.relative_to(ROOT)}: syncPolicy.{key} is not read by the ApplicationSets"
                    )
                elif not isinstance(value, bool):
                    errors.append(
                        f"{path.relative_to(ROOT)}: syncPolicy.{key} must be a boolean"
                    )
    if errors:
        raise SystemExit("\n".join(errors))


if __name__ == "__main__":
    main()
