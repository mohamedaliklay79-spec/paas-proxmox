output "ip" {
  value = split("/", var.ip_cidr)[0]
}

output "url" {
  value = "http://${split("/", var.ip_cidr)[0]}/"
}

output "vm_id" {
  value = var.vm_id
}

output "node" {
  value = var.node
}
