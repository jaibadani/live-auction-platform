# Infrastructure on AWS

Everything that `k8s/` needs: a network in three zones, Postgres with a standby and a read
replica, Redis, Kafka, OpenSearch, a Kubernetes cluster and a registry for each image.

```bash
terraform init
terraform validate
terraform test       # plans against a made-up AWS, needs no account
terraform plan       # needs an AWS account
```

**This has never been applied to a real account.** `validate` and `test` find wrong names, wrong
types and broken rules, but not limits of an account or a combination that AWS refuses. Read the
plan before the first `apply`. It costs money by the hour: three Kafka brokers, two databases,
three NAT gateways and at least three nodes run all the time.

After `apply`:

1. `terraform output connect` prints the command that connects `kubectl`.
2. Build the images for `linux/arm64` and push them to the registries in `terraform output registries`.
3. Put `terraform output settings` into the ConfigMap and the Secret in `k8s/`. The password of the
   database is in Secrets Manager.
4. Install an ingress controller and KEDA, then apply `k8s/`.
