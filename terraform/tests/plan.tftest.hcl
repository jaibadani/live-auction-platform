# Plans everything against a made-up AWS, so it needs no account: terraform test

mock_provider "aws" {
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:ap-south-1:123456789012:key/00000000-0000-0000-0000-000000000000" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/mock" }
  }
  mock_resource "aws_msk_configuration" {
    defaults = { arn = "arn:aws:kafka:ap-south-1:123456789012:configuration/mock/1", latest_revision = 1 }
  }
}

run "no_store_is_public_or_unencrypted" {
  command = plan

  assert {
    condition     = alltrue([for rule in aws_vpc_security_group_ingress_rule.store : rule.cidr_ipv4 == null])
    error_message = "A database must be reachable only from the cluster."
  }
  assert {
    condition     = aws_db_instance.primary.storage_encrypted && !coalesce(aws_db_instance.primary.publicly_accessible, false)
    error_message = "Postgres must be private and encrypted."
  }
  assert {
    condition     = aws_db_instance.primary.multi_az && aws_db_instance.primary.deletion_protection
    error_message = "Losing one zone, or one wrong command, must not lose the bids."
  }
  assert {
    condition     = aws_eks_cluster.main.vpc_config[0].endpoint_public_access == false
    error_message = "The Kubernetes API is private unless admin_cidrs is set."
  }
}

run "subnets_do_not_overlap" {
  command = plan

  assert {
    condition     = length(distinct(concat([for s in aws_subnet.public : s.cidr_block], [for s in aws_subnet.private : s.cidr_block]))) == 6
    error_message = "Two subnets share a range."
  }
}

run "every_image_has_a_registry" {
  command = plan

  assert {
    condition     = length(aws_ecr_repository.service) == length(fileset("${path.module}/../docker", "*.Dockerfile"))
    error_message = "Add the new service to the list in cluster.tf."
  }
}

run "the_api_is_never_open_to_everybody" {
  command = plan
  variables { admin_cidrs = ["0.0.0.0/0"] }
  expect_failures = [var.admin_cidrs]
}

run "two_zones_are_not_enough" {
  command = plan
  variables { zones = ["ap-south-1a", "ap-south-1b"] }
  expect_failures = [var.zones]
}
