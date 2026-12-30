output "connect" {
  description = "Run this to use kubectl."
  value       = "aws eks update-kubeconfig --region ${var.region} --name ${aws_eks_cluster.main.name}"
}

output "registries" {
  value = { for name, repository in aws_ecr_repository.service : name => repository.repository_url }
}

output "settings" {
  description = "For the ConfigMap and the Secret in k8s/."
  value = {
    KAFKA_BOOTSTRAP = aws_msk_cluster.main.bootstrap_brokers
    SEARCH_URL      = "https://${aws_opensearch_domain.main.endpoint}"
    REDIS_URL       = "rediss://${aws_elasticache_replication_group.main.primary_endpoint_address}:6379/0"
    DATABASE_HOST   = aws_db_instance.primary.address
    REPLICA_HOST    = aws_db_instance.replica.address
    DATABASE_SECRET = aws_db_instance.primary.master_user_secret[0].secret_arn
  }
}
