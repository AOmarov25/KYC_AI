package kycai.config

import rego.v1

# Optional allowlist (data.exceptions) for controlled stage/prod exceptions.
default allow_missing_network = {}
default allow_missing_labels = {}
allow_missing_network := data.exceptions.allow_missing_network if data.exceptions.allow_missing_network
allow_missing_labels := data.exceptions.allow_missing_labels if data.exceptions.allow_missing_labels

dangerous_caps := {"SYS_ADMIN", "NET_ADMIN", "SYS_MODULE", "SYS_PTRACE"}

deny contains msg if {
  some name
  input.services[name]
  not input.services[name].networks
  not allow_missing_network[name]
  msg := sprintf("service %s must define networks", [name])
}

deny contains msg if {
  some name
  svc := input.services[name]
  not svc.labels
  not allow_missing_labels[name]
  msg := sprintf("service %s must define monitoring labels", [name])
}

deny contains msg if {
  some name
  svc := input.services[name]
  p := svc.ports[_]
  contains(p, "0.0.0.0")
  msg := sprintf("service %s exposes 0.0.0.0 directly", [name])
}

deny contains msg if {
  some name
  svc := input.services[name]
  caps := svc.cap_add
  cap := caps[_]
  dangerous_caps[upper(cap)]
  msg := sprintf("service %s requests dangerous capability: %s", [name, cap])
}

deny contains msg if {
  some name
  svc := input.services[name]
  svc.user == "root"
  msg := sprintf("service %s runs as root user", [name])
}

deny contains msg if {
  some name
  svc := input.services[name]
  svc.user == "0"
  msg := sprintf("service %s runs as uid 0", [name])
}

deny contains msg if {
  some name
  svc := input.services[name]
  secopts := svc.security_opt
  secopts
  not "no-new-privileges:true" in secopts
  msg := sprintf("service %s must enable no-new-privileges", [name])
}

deny contains msg if {
  some name
  svc := input.services[name]
  drop := svc.cap_drop
  drop
  not "ALL" in drop
  msg := sprintf("service %s must drop all capabilities", [name])
}
