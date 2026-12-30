terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # The state holds passwords. Keep it in a private, encrypted bucket, not on a laptop:
  # backend "s3" {
  #   bucket       = "..."
  #   key          = "auction/terraform.tfstate"
  #   region       = "..."
  #   use_lockfile = true
  # }
}

provider "aws" {
  region = var.region
  default_tags { tags = { project = var.name } }
}
