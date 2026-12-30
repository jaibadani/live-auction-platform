# On Kubernetes

```bash
kubectl apply --dry-run=client -f k8s/          # checks the files, changes nothing
kubectl apply -f k8s/00-namespace.yaml
kubectl apply -f k8s/dev/                       # throwaway Postgres, Redis, Kafka, OpenSearch
kubectl apply -f k8s/
kubectl -n auction wait --for=condition=complete job/migrate-1-0-0 --timeout=5m
kubectl apply -f k8s/autoscaling/               # needs KEDA, see below
```

The nodes must be able to get the images `auction-*:1.0.0`: push them to your registry and change
the names, or load them into a local cluster.

- `11-secret.example.yaml` holds example values. In a real cluster, leave it out and create the
  secret yourself.
- `dev/` is for trying things out. It keeps its data in memory and loses it with the pod. In a real
  cluster, use managed services, such as those in [terraform/](../terraform/README.md).
- `32-ingress.yaml` is for the nginx ingress controller. It sends live updates to their own pods,
  so that watchers and bids do not compete.
- Workers that start before the database is ready restart until it is.

## Growing with the lag

[KEDA](https://keda.sh/docs/latest/deploy/) reads from Kafka how many messages wait and sets the
number of pods: one sequencer for each 50 waiting bids (2 to 12), one notifier for each 500 waiting
events (1 to 12). There are 12 partitions, so more than 12 pods would have nothing to do. The API
grows with its CPU use.

Measured on a one-node k3s cluster with 60 auctions and 500 bids asked for each second, far more
than the node can take:

| Time | Waiting bids per pod | Sequencer pods | Notifier pods |
| --- | --- | --- | --- |
| before | 0 | 2 | 1 |
| +0 s, first reading with lag | 300 | 6 ready | 2 ready |
| +12 s | 96 | 7 ready | 2 ready |
| +23 s | 50 | 12 ready | 2 ready |
| +67 s, flood over | 0 | 12 ready | 3 ready |

All 60 sales had their money held afterwards and no pod restarted. The node was the limit, so this
shows that the pods follow the lag. It does not show how much faster more nodes would be. Pods go
away again after five quiet minutes, slowly, because each change pauses some auctions for a moment.

## What was not tested

The ingress, more than one node, and a cloud cluster.
