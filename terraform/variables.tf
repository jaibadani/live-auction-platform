variable "name" {
  description = "Put in front of the name of everything."
  type        = string
  default     = "auction"
}

variable "region" {
  type    = string
  default = "ap-south-1"
}

variable "zones" {
  description = "Availability zones. Three, so that losing one leaves a majority of Kafka."
  type        = list(string)
  default     = ["ap-south-1a", "ap-south-1b", "ap-south-1c"]

  validation {
    condition     = length(var.zones) == 3
    error_message = "Kafka keeps three copies, one in each zone."
  }
}

variable "cidr" {
  type    = string
  default = "10.20.0.0/16"
}

variable "admin_cidrs" {
  description = "Addresses that may reach the Kubernetes API. Without any, only the VPC can."
  type        = list(string)
  default     = []

  validation {
    condition     = !contains(var.admin_cidrs, "0.0.0.0/0")
    error_message = "Do not open the Kubernetes API to the whole internet."
  }
}

variable "kubernetes_version" {
  type    = string
  default = "1.34"
}

variable "node_type" {
  description = "ARM, so build the images with: docker buildx build --platform linux/arm64"
  type        = string
  default     = "m7g.large"
}

variable "nodes" {
  description = "Smallest and largest number of nodes."
  type        = object({ min = number, max = number })
  default     = { min = 3, max = 10 }
}

variable "database_type" {
  type    = string
  default = "db.m7g.large"
}

variable "cache_type" {
  type    = string
  default = "cache.m7g.large"
}

variable "kafka_type" {
  type    = string
  default = "kafka.m7g.large"
}

variable "search_type" {
  type    = string
  default = "m7g.medium.search"
}
