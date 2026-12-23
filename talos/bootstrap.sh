#!/usr/bin/env bash
set -euo pipefail

# ============================================================================
# Talos Cluster Bootstrap Script
# ============================================================================
#
# Fully bootstraps a Talos Kubernetes cluster with GitOps infrastructure.
# Run this after applying Talos configs and nodes have rebooted.
#
# This script:
#   1. Bootstraps the Talos cluster (talosctl bootstrap)
#   2. Retrieves kubeconfig
#   3. Installs Cilium via Helm when Talos no longer deploys Flannel
#   4. Prompts for required secrets (ArgoCD password and Bitwarden token)
#   5. Creates pre-bootstrap Kubernetes secrets
#   6. Installs core ArgoCD via Helm without HTTPRoutes or ExternalSecrets
#   7. Applies the root GitOps application
#   8. Waits for prerequisite CRDs and the full GitOps ArgoCD configuration
#   9. Verifies the deployment
#
# The script is idempotent - it skips secrets that already exist and only
# prompts for missing ones. Safe to re-run on an existing cluster.
#
# Usage: ./bootstrap.sh

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
KUBERNETES_DIR="${REPO_ROOT}/kubernetes"

log()  { printf "\n==> %s\n" "$*"; }
warn() { printf "[warn] %s\n" "$*"; }
err()  { printf "\n[error] %s\n" "$*" >&2; exit 1; }

# Check if a Kubernetes secret exists
secret_exists() {
  local namespace="$1"
  local name="$2"
  kubectl get secret -n "${namespace}" "${name}" >/dev/null 2>&1
}

check_dependencies() {
  log "Checking dependencies"

  if ! command -v talosctl >/dev/null 2>&1; then
    err "talosctl is required but not installed. See: https://www.talos.dev/latest/introduction/getting-started/#talosctl"
  fi

  if ! command -v kubectl >/dev/null 2>&1; then
    err "kubectl is required but not installed. See: https://kubernetes.io/docs/tasks/tools/"
  fi

  log "talosctl: $(talosctl version --client 2>/dev/null | grep -o 'Tag:.*' | head -1 || echo 'unknown')"
  log "kubectl: $(kubectl version --client -o json 2>/dev/null | grep -o '"gitVersion":"[^"]*"' | head -1 || echo 'unknown')"
}

check_talos_reachable() {
  log "Checking Talos API is reachable"

  if ! talosctl version >/dev/null 2>&1; then
    err "Cannot reach Talos API. Make sure:
  1. Nodes have rebooted after apply-configs.sh
  2. Tailscale is running on the nodes
  3. Your talosctl config points to the correct endpoint
     (Run: talosctl config info)"
  fi
}

bootstrap_talos() {
  log "Bootstrapping Talos cluster"

  # Check if already bootstrapped by verifying etcd is running
  local etcd_state
  etcd_state=$(talosctl services 2>/dev/null | grep -E '^\S+\s+etcd\s+' | awk '{print $3}')

  if [[ "${etcd_state}" == "Running" ]]; then
    log "Cluster already bootstrapped (etcd is running), skipping talosctl bootstrap"
  else
    talosctl bootstrap
    log "Waiting for etcd to start..."
    # Wait for etcd to be running
    local retries=30
    while true; do
      etcd_state=$(talosctl services 2>/dev/null | grep -E '^\S+\s+etcd\s+' | awk '{print $3}')
      if [[ "${etcd_state}" == "Running" ]]; then
        break
      fi
      retries=$((retries - 1))
      if [[ ${retries} -le 0 ]]; then
        err "Timed out waiting for etcd to start"
      fi
      sleep 5
    done
    log "etcd is running"
  fi
}

get_kubeconfig() {
  log "Retrieving kubeconfig"

  local kubeconfig_path="${HOME}/.kube/config"
  mkdir -p "$(dirname "${kubeconfig_path}")"

  # Backup existing kubeconfig if present
  if [[ -f "${kubeconfig_path}" ]]; then
    local backup="${kubeconfig_path}.backup.$(date +%Y%m%d%H%M%S)"
    log "Backing up existing kubeconfig to ${backup}"
    cp "${kubeconfig_path}" "${backup}"
  fi

  talosctl kubeconfig -f "${kubeconfig_path}"
  log "Kubeconfig written to ${kubeconfig_path}"

  # Wait for cluster to be accessible
  log "Waiting for cluster to be accessible..."
  local retries=30
  while ! kubectl cluster-info >/dev/null 2>&1; do
    retries=$((retries - 1))
    if [[ ${retries} -le 0 ]]; then
      err "Timed out waiting for cluster to be accessible"
    fi
    sleep 5
  done
}

install_helm() {
  if ! command -v helm >/dev/null 2>&1; then
    log "Installing Helm"
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    curl -fsSL -o "$tmp/get_helm.sh" https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3
    chmod +x "$tmp/get_helm.sh"
    "$tmp/get_helm.sh"
    trap - EXIT
    rm -rf "$tmp"
  fi
  log "helm: $(helm version --short 2>/dev/null || echo 'unknown')"
}

install_cilium() {
  # Talos deploys Flannel while controlplane.yaml has a KubeFlannelCNIConfig
  # document. Without it the nodes have no CNI until Cilium is installed, and
  # ArgoCD cannot schedule.
  if grep -q '^kind: KubeFlannelCNIConfig' "${SCRIPT_DIR}/patches/controlplane.yaml"; then
    log "Talos deploys Flannel; skipping Cilium"
    return
  fi

  # Once the Application exists, GitOps owns Cilium. See
  # kubernetes/infra/cilium/README.md.
  if kubectl -n argocd get application cilium >/dev/null 2>&1; then
    log "Cilium application already exists; leaving Cilium to GitOps"
    return
  fi

  log "Setting up the Cilium Helm repository"
  helm repo add cilium https://helm.cilium.io --force-update
  helm repo update cilium

  log "Building Helm dependencies for Cilium"
  helm dependency update "${KUBERNETES_DIR}/infra/cilium"

  log "Installing Cilium"
  # The same chart and values the cilium Application renders, so Argo CD
  # adopts these objects unchanged. Upgrade handles an interrupted first run.
  helm upgrade --install cilium "${KUBERNETES_DIR}/infra/cilium" \
    -n kube-system \
    --wait \
    --timeout 10m

  log "Waiting for nodes to become Ready"
  kubectl wait --for=condition=Ready nodes --all --timeout=10m
}

prompt_secrets() {
  log "Collecting secrets"

  # Initialize variables
  ARGOCD_PASSWORD=""
  BW_ACCESS_TOKEN=""
  SKIP_ARGOCD_SECRET=false
  SKIP_BITWARDEN_SECRET=false

  # ArgoCD admin password
  if secret_exists argocd argocd-secret; then
    printf "ArgoCD secret already exists. Update it? [y/N]: "
    read -r response
    if [[ "${response}" =~ ^[Yy]$ ]]; then
      SKIP_ARGOCD_SECRET=false
    else
      printf "    Keeping existing ArgoCD secret\n"
      SKIP_ARGOCD_SECRET=true
    fi
  fi

  if [[ "${SKIP_ARGOCD_SECRET}" == "false" ]]; then
    printf "ArgoCD admin password: "
    read -rs ARGOCD_PASSWORD
    printf "\n"
    if [[ -z "${ARGOCD_PASSWORD}" ]]; then
      err "ArgoCD password is required"
    fi
  fi

  # Bitwarden Secrets Manager access token
  if secret_exists external-secrets bitwarden-access-token; then
    printf "Bitwarden access token already exists. Update it? [y/N]: "
    read -r response
    if [[ "${response}" =~ ^[Yy]$ ]]; then
      SKIP_BITWARDEN_SECRET=false
    else
      printf "    Keeping existing Bitwarden secret\n"
      SKIP_BITWARDEN_SECRET=true
    fi
  fi

  if [[ "${SKIP_BITWARDEN_SECRET}" == "false" ]]; then
    printf "Bitwarden Secrets Manager Access Token (or press Enter to skip): "
    read -rs BW_ACCESS_TOKEN
    printf "\n"
    # This one is optional - external-secrets will be degraded without it but cluster still works
  fi
}

create_secrets() {
  log "Creating pre-bootstrap secrets"

  # ArgoCD namespace and secret
  if [[ "${SKIP_ARGOCD_SECRET}" == "false" ]]; then
    # Check for htpasswd (needed for bcrypt hashing)
    if ! command -v htpasswd >/dev/null 2>&1; then
      err "htpasswd is required for password hashing. Install apache2-utils (Linux) or it's included with macOS."
    fi

    # Hash the ArgoCD password with bcrypt
    local argocd_password_hash
    argocd_password_hash=$(htpasswd -nbBC 10 "" "${ARGOCD_PASSWORD}" | tr -d ':\n')

    log "Creating ArgoCD admin secret"
    kubectl create namespace argocd \
      --dry-run=client -o yaml | kubectl apply -f -

    kubectl create secret generic argocd-secret \
      -n argocd \
      --from-literal=admin.password="${argocd_password_hash}" \
      --from-literal=admin.passwordMtime="$(date +%FT%T%Z)" \
      --dry-run=client -o yaml | kubectl apply -f -
  fi

  # Bitwarden Secrets Manager access token (optional)
  if [[ "${SKIP_BITWARDEN_SECRET}" == "false" ]]; then
    if [[ -n "${BW_ACCESS_TOKEN}" ]]; then
      log "Creating Bitwarden Secrets Manager access token"
      kubectl create namespace external-secrets \
        --dry-run=client -o yaml | kubectl apply -f -

      kubectl create secret generic bitwarden-access-token \
        -n external-secrets \
        --from-literal=token="${BW_ACCESS_TOKEN}" \
        --dry-run=client -o yaml | kubectl apply -f -
    else
      warn "Skipping Bitwarden secret - external-secrets will be degraded until manually configured"
    fi
  fi
}

bootstrap_argocd() {
  # Once the root application exists, GitOps owns ArgoCD. A later Helm upgrade
  # with bootstrap-only values would revert resources managed by that app.
  if kubectl -n argocd get application applications >/dev/null 2>&1; then
    log "Root application already exists; leaving ArgoCD to GitOps"
    return
  fi

  log "Setting up Helm repositories"
  helm repo add argo https://argoproj.github.io/argo-helm --force-update
  helm repo update

  log "Building Helm dependencies for ArgoCD"
  helm dependency update "${KUBERNETES_DIR}/infra/argocd"

  log "Installing core ArgoCD without Gateway API or External Secrets resources"
  # Upgrade handles an interrupted first bootstrap before the root app exists.
  helm upgrade --install argocd "${KUBERNETES_DIR}/infra/argocd" \
    -n argocd \
    -f "${SCRIPT_DIR}/argocd-bootstrap-values.yaml" \
    --wait \
    --timeout 5m

  log "Waiting for ArgoCD deployments to be ready"
  local deployments=(
    argocd-application-controller
    argocd-repo-server
    argocd-server
    argocd-applicationset-controller
    argocd-redis
  )

  for deploy in "${deployments[@]}"; do
    if kubectl -n argocd get deploy "${deploy}" >/dev/null 2>&1; then
      kubectl -n argocd rollout status deploy/"${deploy}" --timeout=5m
    else
      warn "Deployment '${deploy}' not found (skipping)"
    fi
  done
}

apply_gitops() {
  log "Applying root GitOps application"
  kubectl apply -f "${KUBERNETES_DIR}/applications.yaml"
}

wait_for_gitops_handoff() {
  log "Waiting for Gateway API and External Secrets CRDs"
  # The root Application creates the infra ApplicationSet, which installs the
  # CRD owners. The full ArgoCD chart can render only after both APIs exist.
  kubectl wait --for=create --for=condition=Established --timeout=15m \
    crd/httproutes.gateway.networking.k8s.io \
    crd/externalsecrets.external-secrets.io

  log "Waiting for the GitOps-managed ArgoCD application"
  kubectl -n argocd wait --for=create application/argocd --timeout=5m
  # A first automatic sync may have failed while the CRDs were still absent.
  # Let an in-flight sync finish before requesting another one.
  if ! kubectl -n argocd wait --for=jsonpath='{.status.sync.status}'=Synced \
    application/argocd --timeout=2m; then
    kubectl -n argocd patch application argocd --type=merge \
      -p '{"operation":{"sync":{"revision":"main"}}}'
  fi
  kubectl -n argocd wait --for=jsonpath='{.status.sync.status}'=Synced \
    application/argocd --timeout=15m
}

verify_cluster() {
  log "Verifying cluster state"

  printf "\nNodes:\n"
  kubectl get nodes -o wide

  printf "\nArgoCD Applications:\n"
  kubectl get applications -n argocd 2>/dev/null || echo "  (none yet - ArgoCD is syncing)"

  printf "\nPods in argocd namespace:\n"
  kubectl get pods -n argocd

  printf "\nPods in tailscale namespace:\n"
  kubectl get pods -n tailscale 2>/dev/null || echo "  (namespace may not exist yet)"
}

print_summary() {
  log "Bootstrap complete!"

  printf "\nArgoCD is now syncing your infrastructure. This may take a few minutes.\n"
  printf "\nTo check sync status:\n"
  printf "  kubectl get applications -n argocd\n"
  printf "\nOnce the gateway is synced, ArgoCD UI will be available at:\n"
  printf "  https://argocd.catfish-mountain.com (while connected to Tailscale)\n"
  printf "\nLogin with:\n"
  printf "  Username: admin\n"
  printf "  Password: (the password you entered during this script)\n"
}

main() {
  check_dependencies
  check_talos_reachable
  bootstrap_talos
  get_kubeconfig
  install_helm
  install_cilium
  prompt_secrets
  create_secrets
  bootstrap_argocd
  apply_gitops
  wait_for_gitops_handoff
  verify_cluster
  print_summary
}

main "$@"
