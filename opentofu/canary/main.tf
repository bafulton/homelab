# A workspace with nothing outside the cluster to break: it proves that the
# controller can plan, apply and keep state, and that a failure alerts.
#
# No backend block: tofu-controller supplies its Kubernetes backend.

terraform {
  required_version = ">= 1.10"
}

variable "fail" {
  description = "Fail the plan on purpose, to test the OpenTofu Workspace Failing alert."
  type        = bool
  default     = false
}

resource "terraform_data" "canary" {
  input = "applied from the cluster"

  lifecycle {
    precondition {
      condition     = !var.fail
      error_message = "The canary was told to fail (var.fail = true)."
    }
  }
}

output "canary" {
  value = terraform_data.canary.output
}
