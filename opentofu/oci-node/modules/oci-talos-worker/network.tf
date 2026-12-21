resource "oci_core_vcn" "this" {
  compartment_id = var.compartment_ocid
  display_name   = "${var.name}-vcn"
  cidr_blocks    = [var.vcn_cidr]
  dns_label      = local.dns_label

  lifecycle {
    prevent_destroy = true
  }
}

resource "oci_core_internet_gateway" "this" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.this.id
  display_name   = "${var.name}-igw"
  enabled        = true
}

resource "oci_core_route_table" "this" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.this.id
  display_name   = "${var.name}-rt"

  route_rules {
    destination       = "0.0.0.0/0"
    destination_type  = "CIDR_BLOCK"
    network_entity_id = oci_core_internet_gateway.this.id
  }
}

resource "oci_core_security_list" "this" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.this.id
  display_name   = "${var.name}-sl"

  # Unrestricted egress: Tailscale must reach its coordination server (and DERP
  # relays as fallback), and the node pulls images and joins the API over
  # Tailscale.
  egress_security_rules {
    destination      = "0.0.0.0/0"
    destination_type = "CIDR_BLOCK"
    protocol         = "all"
  }

  # Tailscale's direct-path UDP. Without inbound UDP here the peer connection is
  # likelier to fall back to a DERP relay (slower, shared infra); the cross-node
  # pod subnet routes ride this same direct Tailscale path.
  ingress_security_rules {
    source   = "0.0.0.0/0"
    protocol = "17"
    udp_options {
      min = 41641
      max = 41641
    }
  }

  # ICMP path-MTU discovery (frag-needed). Dropping this turns the cross-node
  # MTU mismatch into random mid-stream stalls instead of clean PMTUD - a real
  # hazard across Tailscale's 1280-byte tunnel.
  ingress_security_rules {
    source   = "0.0.0.0/0"
    protocol = "1"
    icmp_options {
      type = 3
      code = 4
    }
  }
}

# DHCP options WITHOUT a SearchDomain. Because the VCN has a dns_label, OCI's
# default DHCP set hands instances the search domain "<vcn_dns_label>.oraclevcn.com".
# OCI's internal resolver SERVFAILs (not NXDOMAIN) for bogus names under it, so
# with the pod resolver's ndots:5 every libc getaddrinfo tries
# "<name>.<vcn_dns_label>.oraclevcn.com" first, hits SERVFAIL, and aborts the
# whole lookup - external names fail to resolve in pods on this node. Keeping
# the Internet+VCN resolver but omitting SearchDomain gives a clean resolv.conf
# (cluster.local searches only), so names resolve like any other node. Standard
# remote-node setting; each cloud provider neutralizes its own DNS injection here.
resource "oci_core_dhcp_options" "this" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.this.id
  display_name   = "${var.name}-dhcp"

  options {
    type        = "DomainNameServer"
    server_type = "VcnLocalPlusInternet"
  }
  # Intentionally no `type = "SearchDomain"` option.
}

resource "oci_core_subnet" "this" {
  compartment_id             = var.compartment_ocid
  vcn_id                     = oci_core_vcn.this.id
  display_name               = "${var.name}-subnet"
  cidr_block                 = var.vcn_cidr
  route_table_id             = oci_core_route_table.this.id
  security_list_ids          = [oci_core_security_list.this.id]
  dhcp_options_id            = oci_core_dhcp_options.this.id
  prohibit_public_ip_on_vnic = false
  dns_label                  = "node"

  lifecycle {
    prevent_destroy = true
  }
}
