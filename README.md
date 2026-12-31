# Platform network

Each environment's private network in Google Cloud, and its public address if it has one. One folder for each environment.

| File | What it describes |
|---|---|
| [dev](dev/network.yaml), [staging](staging/network.yaml), [prod](prod/network.yaml) `network.yaml` | The private network, the address ranges for machines, pods and services, the way out to the internet, and the firewall rule that lets in Google's health checks |
| [prod/edge.yaml](prod/edge.yaml) | Production's public front door: the address, the certificate and the web firewall |

**In use since 30 December 2026**, in all three environments. [platform-management](https://github.com/platform-factory/platform-management) made these networks first. Taking them over changed nothing in Google Cloud.

Two programs on the management cluster do the work. Argo CD copies the files from GitHub to the cluster. Config Connector turns each object in them into the real thing in Google Cloud.

## Change a network

A merge here changes nothing by itself. An administrator applies one environment at a time, dev first.

1. **Open a pull request.** The check allows only the objects, lines and address ranges that fit the rules in [scripts/check.py](scripts/check.py). To allow something new, change those rules in an earlier pull request. The check refuses a pull request that changes a network file together with anything in `scripts/` or `.github/`.
2. **Compare** from the merged commit: `kubectl diff -f dev/network.yaml` on the management cluster. It asks the cluster what would change and stores nothing. It should show only the change you want. Each object also shows the line `argocd.argoproj.io/tracking-id` as removed. That is Argo CD's own mark, so ignore it.
3. **Apply that exact commit** to one environment: sync the Argo CD application `network-dev`, `network-staging` or `network-prod`. Use only a commit that is on `main`. Argo CD does not check this, so check first: `git merge-base --is-ancestor COMMIT origin/main`.
4. **Look again.** `kubectl wait --for=condition=Ready -f dev/network.yaml --timeout=5m` should say `condition met` for every object. Then look at the thing you changed in Google Cloud, before you go on to the next environment.

The address ranges are also in platform-management, in `apps/files/<folder>.json`, because the cluster needs them. Change both.

## Add an environment

This is one of the steps in [platform-management](https://github.com/platform-factory/platform-management#add-an-environment), which also says how to name the folder.

1. Add a line to `ENVIRONMENTS` at the top of [scripts/check.py](scripts/check.py): the folder, and a range of 16 addresses for the cluster's control plane, such as `172.26.255.240/28`. If it may have a public address, add it to `PUBLIC` too. Merge that first.
2. Copy `staging/network.yaml` to the new folder. Replace `staging` with the folder everywhere, and choose ranges that no other environment uses, with the same number after the slash. The check refuses any overlap. For a public address, do the same with `prod/edge.yaml`, and change the domain in all three places.

After the merge, the file still does nothing. Its Argo CD application, `network-<folder>`, appears once platform-management declares the environment.

## What cannot be edited

The check keeps every name, project and link between objects the same, because clusters and the gateway depend on them. A renamed object would be a second object, not a changed one.

Config Connector also refuses a change to the lines below. The comparison then stops with an error that says `immutable`, which means it cannot be changed:

| Object | Cannot change |
|---|---|
| Network | Whether Google adds a subnet in every region |
| Subnet (the network's block of addresses) and router | The region and the network |
| NAT (the way out to the internet) | The region and the router |
| Health check firewall rule | The direction |
| Public address | Everything |
| Domain proof | The domain and the type |
| Certificate | The domains and the location |
| Certificate map entry | The hostname and the map |

**The comparison does not see every limit.** It also accepts a smaller or a different range for a subnet, but Google only lets the main range grow. So a larger range cannot be undone. The pod and service ranges cannot change while a cluster uses them.

**To change something fixed, make a new object beside the old one**, with a new name. Move everything over, then remove the old one. That is rarely small. Clusters find their network by name, and production's gateway finds `prod-edge` by name, so a new region or network also means a new cluster. Plan it as a project of its own, and start by adding the new names to the list in `scripts/check.py`.

## Remove something

**Removing a file, or an object from a file, removes nothing.** That is on purpose, so a mistake cannot take a network away from a running cluster. After the merge, an administrator deletes the object on the management cluster. Google Cloud still keeps the real thing, because every object is marked `abandon`. Delete it there last. In the other order, Config Connector would make it again.

## What is not here

- **The management cluster's own network.** That is in [platform-bootstrap](https://github.com/platform-factory/platform-bootstrap/tree/main/management).
- **Which projects may use a network.** [platform-management](https://github.com/platform-factory/platform-management) attaches each domain's project. It also makes the projects, the clusters and the machines' accounts.
- **Rules between services inside a cluster**, and the gateway that uses the public address. Those are in [platform-config](https://github.com/platform-factory/platform-config/tree/main/fleet).
- **Which services are public.** That is in [edge-config](https://github.com/platform-factory/edge-config).
- **Cloudflare's settings and the domain's records.** Those are set in Cloudflare.
- **What Google adds by itself**, such as the firewall rules it makes for each cluster.

## Limits

- The check reads only these files. It cannot tell whether they match what is live. The comparison can, but only when a person runs it.
- Neither one knows whether a change is a good idea. Read a change to the web firewall with care, because the check does not judge its rules.
- The check and the short list catch mistakes. They do not contain a takeover: whoever controls the management cluster controls these networks.

## Use your own copy

Change the four values at the top of [scripts/check.py](scripts/check.py), and the project names in the files. The check then lists the files that still have ours. `ENVIRONMENTS` lists your environments, which can have other names than ours. The check cannot know your address ranges, region or public domain, so change those yourself. If you have no public domain, leave out `prod/edge.yaml`. If you use something other than Cloudflare in front, replace its addresses there.

Push this first version straight to your `main`, because the check there still has our values and would refuse yours in a pull request.
