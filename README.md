# Platform network

This repository defines each environment's private network in Google Cloud, and its public address if it has one. It has one folder for each environment.

The following table lists what each file describes:

| File | What it describes |
|---|---|
| [`dev/network.yaml`](dev/network.yaml), [`staging/network.yaml`](staging/network.yaml), [`prod/network.yaml`](prod/network.yaml) | The private network, the address ranges for machines, Pods, and services, the way out to the internet, and the firewall rule that lets in Google's health checks. |
| [`sharednp/network.yaml`](sharednp/network.yaml), [`sharedprd/network.yaml`](sharedprd/network.yaml) | The same, for the two [shared services environments](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0038-two-shared-services-environments.md). |
| [`dev/connection.yaml`](dev/connection.yaml), [`staging/connection.yaml`](staging/connection.yaml), [`prod/connection.yaml`](prod/connection.yaml), [`sharedprd/connection.yaml`](sharedprd/connection.yaml) | The private way for logs and metrics to reach `shared-prod`. For more information, see the [private connection](#the-private-connection) section of this page. |
| [`prod/edge.yaml`](prod/edge.yaml) | Production's public front door: the address, the certificate, and the web firewall. |

On December 30, 2026, this repository took over `dev`, `staging`, and `prod` from [`platform-management`](https://github.com/platform-factory/platform-management) without changing the networks in Google Cloud. It also manages both shared environments.

Two programs on the management cluster do the work. Argo CD copies the files from GitHub to the cluster. Config Connector turns each object in them into the real thing in Google Cloud.

## Change a network

A merge here changes nothing by itself. An administrator applies one environment at a time, starting with `dev`.

The address ranges are also in `platform-management`, in `apps/files/FOLDER.json`, where `FOLDER` is the environment's folder, because the cluster needs them. If you change a range, change both.

The following steps use `dev/` in the commands. For another environment, use its folder instead: `staging`, `prod`, `sharednp`, or `sharedprd`.

1. Open a pull request. The check allows only the objects, lines, and address ranges that fit the rules in [`scripts/check.py`](scripts/check.py). To allow something new, change those rules in an earlier pull request. The check refuses a pull request that changes a network file together with anything in `scripts/` or `.github/`.
2. After the merge, compare the whole folder with the management cluster from the merged commit:

   ```bash
   kubectl diff -f dev/
   ```

   The comparison checks all files that the sync applies, including any private connection or public gateway settings. It stores nothing. It should show only the change that you want. Each object also shows the line `argocd.argoproj.io/tracking-id` as removed. That's Argo CD's own mark, so ignore it.
3. Verify that the commit is on `main`, because Argo CD doesn't check this:

   ```bash
   git merge-base --is-ancestor COMMIT origin/main
   ```

   Replace `COMMIT` with the merged commit.
4. Sync the Argo CD application `network-FOLDER` at that exact commit.
5. On the management cluster, wait for the objects:

   ```bash
   kubectl wait --for=condition=Ready -f dev/ --timeout=5m
   ```

   The output should say `condition met` for every object.
6. In Google Cloud, look at the thing that you changed before you go on to the next environment.

## Add an environment

This is one of the steps in [Add an environment in `platform-management`](https://github.com/platform-factory/platform-management#add-an-environment), which also says how to name the folder.

Adding the files takes two pull requests. Merge the first one before you open the second:

1. At the top of [`scripts/check.py`](scripts/check.py), add a line to `ENVIRONMENTS` with the folder, and a range of 16 addresses for the cluster's control plane, such as `172.24.255.240/28`. If the environment can have a public address, add it to `PUBLIC` too.
2. Add the environment's files:
   1. Copy `staging/network.yaml` to the new folder.
   2. Replace `staging` with the folder everywhere.
   3. Choose ranges that no other environment uses, with the same number after the slash. The check refuses any overlap.
   4. For a public address, do the same with `prod/edge.yaml`, and change the domain in all three places.

After the merge, the network stays unchanged. When management declares the environment, do the following:

1. Sync `network-FOLDER` and the environment's machine grants. Replace `FOLDER` with the environment's folder.
2. [Activate the request](https://github.com/platform-factory/platform-management#activation).
3. Verify project ownership, and only then sync registry access.

## The private connection

The networks are separate on purpose, so no traffic can pass between them. The private connection is the one exception. Think of a mail slot: `dev`, `staging`, and `prod` can each push logs and metrics through their own, and nobody can reach back through it. One slot doesn't lead to another. Google calls this Private Service Connect. The receiver in [`platform-config`](https://github.com/platform-factory/platform-config/tree/main/fleet/tools) decides who can send, and under which name the data is stored.

The connection costs about $40 a month: $7 for each sender's address, and $18 for the load balancer in front of the receiver. Each GiB sent adds about $0.02.

### Set up the connection

The order of these steps matters, because each step needs the one before it:

1. In `platform-management`, let Argo CD make two more kinds of object here, `ComputeForwardingRule` and `ComputeServiceAttachment`. Merge and sync that change before you continue.
2. Sync `network-sharedprd`. This makes the small range that senders appear to come from.
3. In `platform-config`, turn on the receiver. The cluster then makes a load balancer with a name that Google picks.
4. Get the name of the load balancer, which the cluster writes on the `Service` object:

   ```bash
   kubectl -n platform-receiver describe service receiver | grep tcp-forwarding-rule
   ```

5. Add the attachment to `sharedprd/connection.yaml`:

   ```yaml
   ---
   # Lets exactly three projects reach the receiver, with one connection each.
   apiVersion: compute.cnrm.cloud.google.com/v1beta1
   kind: ComputeServiceAttachment
   metadata:
     name: sharedprd-receiver
     namespace: environments
     labels:
       app.kubernetes.io/managed-by: platform-management
     annotations:
       cnrm.cloud.google.com/deletion-policy: abandon
       cnrm.cloud.google.com/state-into-spec: absent
   spec:
     projectRef:
       name: pf-b62b8328-sharedprd-platform
     location: us-central1
     connectionPreference: ACCEPT_MANUAL
     consumerAcceptLists:
       - projectRef:
           name: pf-b62b8328-dev-platform
         connectionLimit: 1
       - projectRef:
           name: pf-b62b8328-staging-platform
         connectionLimit: 1
       - projectRef:
           name: pf-b62b8328-prod-platform
         connectionLimit: 1
     natSubnets:
       - name: sharedprd-connection
     enableProxyProtocol: false
     targetServiceRef:
       external: projects/pf-b62b8328-sharedprd-platform/regions/us-central1/forwardingRules/LOAD_BALANCER_NAME
   ```

   Replace `LOAD_BALANCER_NAME` with the name from the previous step.
6. Merge the change, and then sync `network-sharedprd`. Wait until the attachment is `Ready`.
7. Sync `network-dev`.
8. In `platform-config`, turn on development's collector. Look at it for a while before you continue.
9. Repeat the previous two steps for staging, and then for production.

### Replace the receiver's `Service` object

While the attachment exists, Google refuses to change or delete the load balancer behind it. A new load balancer has a new name, and the attachment can't be pointed at it. To replace the receiver's `Service` object, do the following:

1. [Remove the attachment](#remove-something), also in Google Cloud.
2. Repeat steps 3 through 6 in the [Set up the connection](#set-up-the-connection) section of this page.

<a name="what-cannot-be-edited"></a>

## Fixed settings

The check keeps every name, project, and link between objects the same, because clusters and the gateway depend on them. A renamed object would be a second object, not a changed one.

Config Connector also refuses a change to the settings in the following table. The comparison then stops with an error that says `immutable`, which means that the setting can't be changed.

| Object | Fixed settings |
|---|---|
| Network | Whether Google adds a subnet in every region |
| Subnet (the network's block of addresses) and router | The region and the network |
| Network Address Translation (NAT), the way out to the internet | The region and the router |
| Health check firewall rule | The direction |
| Public address | Everything |
| Domain proof | The domain and the type |
| Certificate | The domains and the location |
| Certificate map entry | The hostname and the map |
| Private connection's address | Everything |
| Private connection's attachment | The region and the load balancer that it leads to |

The comparison doesn't show every limit. It also accepts a smaller or a different range for a subnet, but Google only lets the main range grow. So a larger range can't be undone. The Pod and service ranges can't change while a cluster uses them.

### Replace an object that has a fixed setting

To change something fixed, do the following:

1. Add the new names to the list in `scripts/check.py`.
2. Make a new object beside the old one, with a new name.
3. Move everything over.
4. Remove the old object.

That's rarely small, so plan it as a project of its own. Clusters find their network by name, and production's gateway finds `prod-edge` by name, so a new region or network also means a new cluster.

## Remove something

Removing a file, or an object from a file, removes nothing. That's on purpose, so a mistake can't take a network away from a running cluster. After the merge, an administrator does the following, in this order:

1. On the management cluster, delete the object. Google Cloud still keeps the real thing, because every object is marked `abandon`.
2. In Google Cloud, delete the real thing.

In the other order, Config Connector would make it again.

## Items outside this repository

This repository doesn't contain the following:

- **The management cluster's own network.** That's in [`platform-bootstrap`](https://github.com/platform-factory/platform-bootstrap/tree/main/management).
- **Which projects can use a network.** [`platform-management`](https://github.com/platform-factory/platform-management) attaches each domain's project. It also makes the projects, the clusters, and the machines' accounts.
- **Rules between services inside a cluster, and the gateway that uses the public address.** Those are in [`platform-config`](https://github.com/platform-factory/platform-config/tree/main/fleet).
- **Which services are public.** That's in [`edge-config`](https://github.com/platform-factory/edge-config).
- **Cloudflare's settings and the domain's records.** Those are set in Cloudflare.
- **What Google adds by itself.** An example is the firewall rules that it makes for each cluster.

## Limits

The checks have the following limits:

- The check reads only these files. It can't tell whether they match what's live. The comparison can, but only when a person runs it.
- Neither one knows whether a change is a good idea. Read a change to the web firewall with care, because the check doesn't judge its rules.
- The check and the short list catch mistakes. They don't contain a takeover: whoever controls the management cluster controls these networks.

## Use your own copy

To set up your own copy, do the following:

1. Change the six values at the top of [`scripts/check.py`](scripts/check.py), and the project names in the files. The check then lists the files that still have ours. `ENVIRONMENTS` lists your environments, which can have other names than ours.
2. Change the address ranges, region, and public domain yourself, because the check can't know them.
3. If you have no public domain, leave out `prod/edge.yaml`. If you use something other than Cloudflare in front, replace its addresses there.
4. Push this first version straight to your `main`. The check there still has our values and would refuse yours in a pull request.
