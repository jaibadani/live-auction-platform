# One key for all data at rest.
resource "aws_kms_key" "main" {
  description         = "${var.name}: data at rest"
  enable_key_rotation = true
}

# ---- Postgres: the only place where a bid is final ----

resource "aws_db_subnet_group" "main" {
  name       = var.name
  subnet_ids = local.private_subnets
}

resource "aws_db_instance" "primary" {
  identifier                   = "${var.name}-primary"
  engine                       = "postgres"
  engine_version               = "16"
  instance_class               = var.database_type
  allocated_storage            = 100
  max_allocated_storage        = 1000
  storage_type                 = "gp3"
  storage_encrypted            = true
  kms_key_id                   = aws_kms_key.main.arn
  db_name                      = "auction"
  username                     = "auction"
  manage_master_user_password  = true # kept in Secrets Manager, not in the state
  db_subnet_group_name         = aws_db_subnet_group.main.name
  vpc_security_group_ids       = [aws_security_group.store["postgres"].id]
  multi_az                     = true # a synchronous standby: no accepted bid is lost
  backup_retention_period      = 14
  deletion_protection          = true
  skip_final_snapshot          = false
  final_snapshot_identifier    = "${var.name}-final"
  performance_insights_enabled = true
}

# For the auction lists and the bid history.
resource "aws_db_instance" "replica" {
  identifier             = "${var.name}-replica"
  replicate_source_db    = aws_db_instance.primary.identifier
  instance_class         = var.database_type
  storage_encrypted      = true
  vpc_security_group_ids = [aws_security_group.store["postgres"].id]
  skip_final_snapshot    = true
}

# ---- Redis: cache, rate limits, live updates. Nothing here is the only copy. ----

resource "aws_elasticache_subnet_group" "main" {
  name       = var.name
  subnet_ids = local.private_subnets
}

resource "aws_elasticache_replication_group" "main" {
  replication_group_id       = var.name
  description                = "Cache, rate limits and live updates"
  engine                     = "redis"
  engine_version             = "7.1"
  node_type                  = var.cache_type
  num_cache_clusters         = 2
  automatic_failover_enabled = true
  multi_az_enabled           = true
  at_rest_encryption_enabled = true
  transit_encryption_enabled = true # so REDIS_URL starts with rediss://
  subnet_group_name          = aws_elasticache_subnet_group.main.name
  security_group_ids         = [aws_security_group.store["redis"].id]
}

# ---- Kafka: bids on their way to the sequencer, and all events ----

resource "aws_msk_configuration" "main" {
  name           = var.name
  kafka_versions = ["3.9.x"]
  # A message counts as written once two of the three copies have it.
  server_properties = <<-E
    default.replication.factor=3
    min.insync.replicas=2
    transaction.state.log.replication.factor=3
    transaction.state.log.min.isr=2
    offsets.topic.replication.factor=3
    auto.create.topics.enable=false
    unclean.leader.election.enable=false
  E
}

resource "aws_msk_cluster" "main" {
  cluster_name           = var.name
  kafka_version          = "3.9.x"
  number_of_broker_nodes = 3

  broker_node_group_info {
    instance_type   = var.kafka_type
    client_subnets  = local.private_subnets
    security_groups = [aws_security_group.store["kafka"].id]
    storage_info {
      ebs_storage_info { volume_size = 200 }
    }
  }

  configuration_info {
    arn      = aws_msk_configuration.main.arn
    revision = aws_msk_configuration.main.latest_revision
  }

  # The app connects without TLS or a login so far. The security group lets only the cluster in.
  client_authentication { unauthenticated = true }
  encryption_info {
    encryption_at_rest_kms_key_arn = aws_kms_key.main.arn
    encryption_in_transit {
      client_broker = "TLS_PLAINTEXT"
      in_cluster    = true
    }
  }
}

# ---- OpenSearch: can be rebuilt from Postgres at any time ----

resource "aws_opensearch_domain" "main" {
  domain_name    = var.name
  engine_version = "OpenSearch_2.19"

  cluster_config {
    instance_type          = var.search_type
    instance_count         = 2
    zone_awareness_enabled = true
    zone_awareness_config { availability_zone_count = 2 }
  }

  ebs_options {
    ebs_enabled = true
    volume_type = "gp3"
    volume_size = 50
  }

  vpc_options {
    subnet_ids         = slice(local.private_subnets, 0, 2)
    security_group_ids = [aws_security_group.store["search"].id]
  }

  encrypt_at_rest {
    enabled    = true
    kms_key_id = aws_kms_key.main.arn
  }
  node_to_node_encryption { enabled = true }
  domain_endpoint_options { enforce_https = true }

  # Reachable only inside the VPC, and there only for the cluster.
  access_policies = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { AWS = "*" }
      Action    = "es:ESHttp*"
      Resource  = "arn:aws:es:${var.region}:${data.aws_caller_identity.current.account_id}:domain/${var.name}/*"
    }]
  })
}

data "aws_caller_identity" "current" {}
