###############################################################################
# Template Terraform unique et paramétrable de la plateforme PaaS.
# Selon var.machine_type, il crée soit un conteneur LXC, soit une VM clonée
# depuis un template cloud-init Ubuntu. Une ressource de provisionnement
# envoie ensuite les scripts et les exécute par SSH sur la nouvelle machine.
###############################################################################

terraform {
  required_version = ">= 1.5"
  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.66"
    }
  }
}

# Le jeton d'API est lu dans PROXMOX_VE_API_TOKEN (variable d'environnement
# transmise par le backend). Il n'est jamais écrit dans les fichiers.
provider "proxmox" {
  endpoint = var.pve_endpoint
  insecure = var.pve_insecure
}

locals {
  is_lxc   = var.machine_type == "lxc"
  ssh_user = local.is_lxc ? "root" : "paas"
  sudo     = local.is_lxc ? "" : "sudo "
  host_ip  = split("/", var.ip_cidr)[0]
  tags     = ["paas", var.framework, var.machine_type]
}

# ---------------------------------------------------------------- Conteneur LXC
resource "proxmox_virtual_environment_container" "ct" {
  count       = local.is_lxc ? 1 : 0
  node_name   = var.node
  vm_id       = var.vm_id
  description = "PaaS - ${var.app_name} (${var.framework}) - ${var.repo_url}"
  tags        = local.tags

  unprivileged  = true
  start_on_boot = true
  started       = true

  features {
    nesting = true
  }

  initialization {
    hostname = var.app_name

    ip_config {
      ipv4 {
        address = var.ip_cidr
        gateway = var.gateway
      }
    }

    dns {
      servers = [var.dns]
    }

    user_account {
      keys = [trimspace(file(var.ssh_public_key_path))]
    }
  }

  cpu {
    cores = var.cores
  }

  memory {
    dedicated = var.memory
    swap      = 512
  }

  disk {
    datastore_id = var.datastore
    size         = var.disk_size
  }

  network_interface {
    name   = "eth0"
    bridge = var.bridge
  }

  operating_system {
    template_file_id = var.lxc_template
    type             = "debian"
  }
}

# ------------------------------------------------------------ Machine virtuelle
resource "proxmox_virtual_environment_vm" "vm" {
  count       = local.is_lxc ? 0 : 1
  name        = var.app_name
  node_name   = var.node
  vm_id       = var.vm_id
  description = "PaaS - ${var.app_name} (${var.framework}) - ${var.repo_url}"
  tags        = local.tags
  on_boot     = true
  started     = true

  clone {
    vm_id     = var.vm_template_id
    node_name = var.vm_template_node
    full      = true
  }

  agent {
    enabled = false
  }

  cpu {
    cores = var.cores
  }

  memory {
    dedicated = var.memory
  }

  disk {
    datastore_id = var.datastore
    interface    = "scsi0"
    size         = var.disk_size
  }

  network_device {
    bridge = var.bridge
  }

  initialization {
    datastore_id = var.datastore

    ip_config {
      ipv4 {
        address = var.ip_cidr
        gateway = var.gateway
      }
    }

    dns {
      servers = [var.dns]
    }

    user_account {
      username = "paas"
      keys     = [trimspace(file(var.ssh_public_key_path))]
    }
  }

  # Sans KVM imbriqué, le démarrage d'une VM peut être lent.
  timeout_create = 1800
  timeout_clone  = 1800
}

# ------------------------------------------------- Provisionnement par SSH
resource "terraform_data" "provision" {
  depends_on = [
    proxmox_virtual_environment_container.ct,
    proxmox_virtual_environment_vm.vm,
  ]

  # Toute modification de ces valeurs relance le déploiement.
  triggers_replace = [var.repo_url, var.branch, var.framework]

  connection {
    type        = "ssh"
    host        = local.host_ip
    user        = local.ssh_user
    private_key = file(var.ssh_private_key_path)
    timeout     = "20m"
  }

  provisioner "file" {
    source      = "${path.module}/scripts/install_framework.sh"
    destination = "/tmp/install_framework.sh"
  }

  provisioner "file" {
    source      = "${path.module}/scripts/deploy_app.sh"
    destination = "/tmp/deploy_app.sh"
  }

  # Les valeurs ont été validées par le backend (listes blanches et expressions
  # régulières) et sont de plus passées entre apostrophes.
  provisioner "remote-exec" {
    inline = [
      "${local.sudo}bash /tmp/install_framework.sh '${var.framework}'",
      "${local.sudo}bash /tmp/deploy_app.sh '${var.framework}' '${var.repo_url}' '${var.branch}' '${var.app_name}'",
    ]
  }
}
