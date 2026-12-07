variable "pve_endpoint" {
  description = "URL de l'API Proxmox, ex. https://192.168.131.11:8006/"
  type        = string
}

variable "pve_insecure" {
  description = "Accepter un certificat auto-signé"
  type        = bool
  default     = true
}

variable "machine_type" {
  description = "lxc ou vm"
  type        = string
  validation {
    condition     = contains(["lxc", "vm"], var.machine_type)
    error_message = "machine_type doit valoir lxc ou vm."
  }
}

variable "app_name" {
  type = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,30}[a-z0-9]$", var.app_name))
    error_message = "Nom d'application invalide."
  }
}

variable "framework" {
  type = string
  validation {
    condition     = contains(["django", "flask", "nodejs", "laravel", "static"], var.framework)
    error_message = "Framework non pris en charge."
  }
}

variable "repo_url" {
  type = string
  validation {
    condition     = can(regex("^https://github\\.com/[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$", var.repo_url))
    error_message = "Seules les URL https://github.com/utilisateur/projet sont acceptées."
  }
}

variable "branch" {
  type    = string
  default = "main"
  validation {
    condition     = can(regex("^[A-Za-z0-9._/-]{1,100}$", var.branch))
    error_message = "Nom de branche invalide."
  }
}

variable "node" {
  description = "Nœud Proxmox cible"
  type        = string
}

variable "vm_id" {
  type = number
}

variable "cores" {
  type    = number
  default = 1
}

variable "memory" {
  description = "Mémoire en Mo"
  type        = number
  default     = 512
}

variable "disk_size" {
  description = "Taille du disque en Go"
  type        = number
  default     = 4
}

variable "ip_cidr" {
  description = "Adresse IP statique avec masque, ex. 192.168.131.100/24"
  type        = string
}

variable "gateway" {
  type = string
}

variable "dns" {
  type = string
}

variable "bridge" {
  type    = string
  default = "vmbr0"
}

variable "datastore" {
  type    = string
  default = "local-lvm"
}

variable "lxc_template" {
  description = "Template LXC, ex. local:vztmpl/debian-13-standard_13.6-1_amd64.tar.zst"
  type        = string
  default     = ""
}

variable "vm_template_id" {
  description = "VMID du template cloud-init Ubuntu"
  type        = number
  default     = 9000
}

variable "vm_template_node" {
  type    = string
  default = "pve1"
}

variable "ssh_public_key_path" {
  type = string
}

variable "ssh_private_key_path" {
  type = string
}
