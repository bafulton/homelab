{{/* Infrastructure-owned peers. Apps name them in rules instead of repeating
their selectors. They live in a template rather than values so that other
shared charts get the same peers and apps cannot redefine them. Each peer is
exactly one of:
  endpoints: Cilium endpoint selector labels, namespace included
  entities:  Cilium entities
  cidrs:     CIDR blocks, with optional except
  cidrGroupLabels: labels selecting CiliumCIDRGroups
*/}}
{{- define "network-access.peers" -}}
# The API server, wherever its endpoints live.
kube-apiserver:
  entities: [kube-apiserver]
# The home nodes' tailnet addresses: the CIDR groups each home node's
# subnet-route-steering pod publishes for itself. A home node's traffic to a
# pod on a remote node arrives from one, so the API server's calls to a
# webhook or aggregated API there name this beside kube-apiserver.
home-node-tailnet:
  cidrGroupLabels:
    homelab.io/cidr-group: home-node-tailnet
# Traefik on the administrative gateway (kubernetes/infra/traefik-admin).
admin-gateway:
  endpoints:
    k8s:io.kubernetes.pod.namespace: traefik-admin
    app.kubernetes.io/name: traefik
# Traefik on the household and public gateway (kubernetes/infra/traefik-apps).
apps-gateway:
  endpoints:
    k8s:io.kubernetes.pod.namespace: traefik-apps
    app.kubernetes.io/name: traefik
# The SigNoz collector that scrapes workloads (kubernetes/infra/signoz-k8s-infra).
# The per-node agents read the kubelet and host, never app pods.
metrics:
  endpoints:
    k8s:io.kubernetes.pod.namespace: signoz
    app.kubernetes.io/name: k8s-infra
    app.kubernetes.io/component: otel-deployment
# IPv4 except RFC1918, link-local and the tailnet's 100.64.0.0/10, so LAN,
# cluster and tailnet addresses stay out of reach.
internet:
  cidrs:
    - cidr: 0.0.0.0/0
      except:
        - 10.0.0.0/8
        - 100.64.0.0/10
        - 172.16.0.0/12
        - 192.168.0.0/16
        - 169.254.0.0/16
{{- end -}}

{{/* The egress rule that puts a workload's DNS through Cilium's DNS proxy,
added to every policy with fqdns peers. It trusts only the cluster's kube-dns
pods, on the same ports the cluster-wide baseline allows, and allows every
name: the policy's fqdns peers decide where the workload may connect. */}}
{{- define "network-access.dns-proxy" -}}
toEndpoints:
  - matchLabels:
      k8s:io.kubernetes.pod.namespace: kube-system
      k8s-app: kube-dns
toPorts:
  - ports:
      - port: "53"
        protocol: UDP
      - port: "53"
        protocol: TCP
    rules:
      dns:
        - matchPattern: "*"
{{- end -}}
