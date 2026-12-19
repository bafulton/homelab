"""Validate repository metadata consumed by the Argo CD ApplicationSets."""

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
SYNC_OPTIONS = {"autoSync", "serverSideApply", "prune", "selfHeal"}
POD_SECURITY_LEVELS = {"privileged", "baseline", "restricted"}


def main() -> None:
    errors = []
    pod_security_owner = {}
    for area in ("infra", "apps"):
        for path in sorted((ROOT / "kubernetes" / area).glob("*/values.yaml")):
            values = yaml.safe_load(path.read_text())
            if not isinstance(values, dict):
                errors.append(f"{path.relative_to(ROOT)}: values must be a mapping")
                continue
            level = values.get("podSecurity")
            if level is not None and level not in POD_SECURITY_LEVELS:
                errors.append(
                    f"{path.relative_to(ROOT)}: podSecurity must be one of {sorted(POD_SECURITY_LEVELS)}"
                )
            if (path.parent / "templates" / "namespace.yaml").exists():
                errors.append(
                    f"{path.relative_to(ROOT)}: set podSecurity instead of templating the Namespace;"
                    " a Namespace manifest overrides the ApplicationSet's labels"
                )
            namespace = values.get("namespace", path.parent.name)
            if level is not None:
                if namespace in pod_security_owner:
                    errors.append(
                        f"{path.relative_to(ROOT)}: namespace {namespace} already gets podSecurity"
                        f" from {pod_security_owner[namespace]}; set it in one app only"
                    )
                pod_security_owner[namespace] = path.relative_to(ROOT)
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
