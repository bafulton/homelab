# NVIDIA device plugin

Advertises NVIDIA GPUs to Kubernetes as the `nvidia.com/gpu` resource. Today
that is the Quadro P400 in the `research` worker.

## How the pieces fit

| Layer | Provided by |
|---|---|
| Kernel driver (R580 LTS, proprietary) | Talos extension `nonfree-kmod-nvidia-lts`, modules loaded in `talos/patches/nodes/research.yaml` |
| Container runtime handler `nvidia` | Talos extension `nvidia-container-toolkit-lts` |
| `RuntimeClass` `nvidia` | `templates/runtimeclass.yaml` |
| Node selection | Talos node label `nvidia.com/gpu.present=true` |
| `nvidia.com/gpu` resource | This chart's device plugin DaemonSet |

Both extensions carry the driver version in their tag and must match. The R580
branch is the last that supports Pascal (the P400), so check NVIDIA's
supported-chips list for the driver whenever `talosVersion` changes.

This is the standalone plugin rather than NVIDIA's GPU Operator: the driver and
toolkit already come from Talos, and the Operator's bundled Node Feature
Discovery would conflict with the one `intel-device-plugins` runs.

## Using a GPU

A pod needs three things: the runtime class, the resource request, and a
toleration for the research node's taint.

```yaml
spec:
  runtimeClassName: nvidia
  tolerations:
    - key: dedicated
      operator: Equal
      value: research
      effect: NoSchedule
  containers:
    - name: app
      resources:
        limits:
          nvidia.com/gpu: 1
```

The `RuntimeClass` adds the `nvidia.com/gpu.present=true` node selector itself.

## Checking it

```bash
kubectl get node research -o jsonpath='{.status.allocatable.nvidia\.com/gpu}'   # 1
kubectl logs -n nvidia-device-plugin -l app.kubernetes.io/name=nvidia-device-plugin
```
