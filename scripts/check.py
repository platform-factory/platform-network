#!/usr/bin/env python3
"""Check every file here against the short list of networking this platform needs. No cloud calls.

  python3 scripts/check.py [--before FOLDER]    FOLDER holds main's copy
  python3 scripts/check.py --self-test          prove that known mistakes are refused
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
# A copy of this project changes these six values, and the same prefix in the files.
PREFIX = "pf-b62b8328"
# Every environment has a line here and a folder of that name. The range is its cluster's control plane. That
# is in use but not in these files. Both come from apps/files/<folder>.json in platform-management.
ENVIRONMENTS = {"dev": "172.28.255.240/28", "staging": "172.29.255.240/28", "prod": "172.27.255.240/28",
                "sharednp": "172.26.255.240/28", "sharedprd": "172.25.255.240/28"}
# The ones that may have a public address. Only an environment that platform-management marks as production can.
PUBLIC = ["prod"]
# The management cluster's own ranges. Also in use, and also not in these files.
MANAGEMENT = ["10.240.0.0/24", "10.241.0.0/19", "10.242.0.0/22", "172.30.255.240/28"]
PRIVATE = [IPv4Network(block) for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
# The private connection: who may send logs and metrics, and which environment receives them. platform-config
# has the same under "connection" in fleet/dev/values.yaml.
SENDERS = ["dev", "staging", "prod"]
RECEIVER = "sharedprd"
# Google's health checks come from these two ranges.
HEALTH_CHECKS = ("35.191.0.0/16", "130.211.0.0/22")


def belongs():
    """Every file that may be here. Argo CD applies whatever is in the folders, so a file with a
    surprising name could do harm unread."""
    return {
        ".github/CODEOWNERS", ".github/workflows/check.yml", ".gitignore", "CITATION.cff", "LICENSE", "NOTICE",
        "README.md", "scripts/check.py", *(f"{env}/network.yaml" for env in ENVIRONMENTS),
        *(f"{env}/edge.yaml" for env in PUBLIC if env in ENVIRONMENTS),
        *(f"{env}/connection.yaml" for env in (*SENDERS, RECEIVER) if env in ENVIRONMENTS),
    }


# The rules below look at one value and return what is wrong with it, or nothing.
def anything(value):
    return None


def private(value):
    try:
        network = IPv4Network(str(value))
    except ValueError:
        return "is not an address range"
    return None if any(network.subnet_of(block) for block in PRIVATE) else "is not a private range"


def health_checks(value):
    # A rule without this line would let in every address.
    if not isinstance(value, list) or not value or not all(source in HEALTH_CHECKS for source in value):
        return "may name only Google's health check ranges, " + " and ".join(HEALTH_CHECKS)
    return None


def single_ports(value):
    for rule in value if isinstance(value, list) and value else [None]:
        if not isinstance(rule, dict) or set(rule) != {"protocol", "ports"} or rule["protocol"] != "tcp" \
                or not isinstance(rule["ports"], list) or not rule["ports"] \
                or not all(isinstance(port, str) and re.fullmatch("[0-9]+", port) for port in rule["ports"]):
            return "should list TCP ports one by one, each in quotes"
    return None


def one_address(value):
    # problems() also checks that it is one of the environment's own.
    try:
        IPv4Address(value if isinstance(value, str) else "")
    except ValueError:
        return "is not an address"
    return None


def link(start, env, kind, name="[a-z][-a-z0-9]*"):
    """The rule for a full Google name in one environment's project. Config Connector wants some with a start."""
    path = f"{re.escape(start)}projects/{PREFIX}-{env}-platform/regions/[a-z0-9-]+/{kind}/{name}"

    def rule(value):
        if isinstance(value, str) and re.fullmatch(path, value):
            return None
        return f"should be {start}projects/{PREFIX}-{env}-platform/regions/, a region, /{kind}/ and a name"
    return rule


def allowed(env):
    """Every object one environment may have: file, kind, name, and what its spec must say.

    A plain value is fixed. Either it points at another object, or a change to it would not be safe.
    A pair can change: the rule the new value must pass, and an example for the self-test.
    """
    name = f"{env}-{{}}".format
    network = {"networkRef": {"name": name("vpc")}, "region": (anything, "us-central1")}
    number = 10 * list(ENVIRONMENTS).index(env)

    def block(second):
        return private, f"10.{number + second}.0.0/24"

    yield "network", "ComputeSharedVPCHostProject", name("host"), None
    yield "network", "ComputeNetwork", name("vpc"), {
        "autoCreateSubnetworks": False, "routingMode": (anything, "REGIONAL")}
    yield "network", "ComputeSubnetwork", name("subnet"), {
        **network,
        "privateIpGoogleAccess": (anything, True),
        "ipCidrRange": block(0),
        # The cluster finds these two by name.
        "secondaryIpRange": [
            {"rangeName": "pods", "ipCidrRange": block(1)}, {"rangeName": "services", "ipCidrRange": block(2)}],
    }
    yield "network", "ComputeRouter", name("router"), network
    yield "network", "ComputeRouterNAT", name("nat"), {
        "region": network["region"],
        "routerRef": {"name": name("router")},
        "natIpAllocateOption": (anything, "AUTO_ONLY"),
        "sourceSubnetworkIpRangesToNat": (anything, "ALL_SUBNETWORKS_ALL_IP_RANGES"),
        "logConfig": (anything, {"enable": True, "filter": "ERRORS_ONLY"}),
    }
    yield "network", "ComputeFirewall", name("health"), {
        "networkRef": network["networkRef"],
        "direction": "INGRESS",
        "sourceRanges": (health_checks, list(HEALTH_CHECKS)),
        "targetServiceAccounts": [{"name": f"gke-{env}-nodes"}],
        "allow": (single_ports, [{"protocol": "tcp", "ports": ["8080"]}]),
    }
    google, place = "https://www.googleapis.com/compute/v1/", f"projects/{PREFIX}-{env}-platform/regions/us-central1"
    if env in SENDERS:
        # An address of its own that leads to the receiver, and nowhere else. Nothing can come back in through it.
        yield "connection", "ComputeAddress", name("shared"), {
            "location": network["region"],
            "addressType": "INTERNAL",
            "address": (one_address, f"10.{number}.0.100"),
            "subnetworkRef": {"name": name("subnet")},
        }
        yield "connection", "ComputeForwardingRule", name("shared"), {
            "location": network["region"],
            "loadBalancingScheme": "",  # Google wants it empty for this use.
            "networkRef": network["networkRef"],
            "ipAddress": {"addressRef": {
                "external": (link(google, env, "addresses", name("shared")), f"{google}{place}/addresses/{name('shared')}")}},
            "target": {"serviceAttachmentRef": {"name": f"{RECEIVER}-receiver"}},
        }
    if env == RECEIVER:
        yield "connection", "ComputeSubnetwork", name("connection"), {
            **network, "purpose": "PRIVATE_SERVICE_CONNECT", "ipCidrRange": block(3)}
        yield "connection", "ComputeServiceAttachment", name("receiver"), {
            "projectRef": {"name": f"{PREFIX}-{env}-platform"},
            "location": network["region"],
            # Only these projects, with one connection each. Anybody else would wait for a yes that never comes.
            "connectionPreference": "ACCEPT_MANUAL",
            "consumerAcceptLists": [
                {"projectRef": {"name": f"{PREFIX}-{sender}-platform"}, "connectionLimit": 1} for sender in SENDERS],
            "natSubnets": [{"name": name("connection")}],
            "enableProxyProtocol": False,
            # The cluster makes the load balancer in front of the receiver, and Google picks its name.
            "targetServiceRef": {"external": (link("", env, "forwardingRules"), f"{place}/forwardingRules/a0123456789")},
        }
    if env not in PUBLIC:
        return
    # The cluster's gateway finds the address, the certificate map and the web firewall by this name.
    edge = {"name": name("edge")}
    project = {"projectRef": {"name": f"{PREFIX}-{env}-platform"}}
    yield "edge", "ComputeAddress", edge["name"], {
        "location": "global", "addressType": "EXTERNAL", "ipVersion": (anything, "IPV4")}
    yield "edge", "ComputeSecurityPolicy", edge["name"], {
        "type": "CLOUD_ARMOR", "rule": (anything, [{"action": "allow", "priority": 1, "preview": True}])}
    yield "edge", "CertificateManagerDNSAuthorization", edge["name"], {
        **project, "domain": (anything, "example.com"), "type": (anything, "PER_PROJECT_RECORD")}
    yield "edge", "CertificateManagerCertificate", edge["name"], {
        **project,
        "location": "global",
        "managed": {"domains": (anything, ["*.example.com"]), "dnsAuthorizationsRefs": [edge]},
    }
    yield "edge", "CertificateManagerCertificateMap", edge["name"], project
    yield "edge", "CertificateManagerCertificateMapEntry", edge["name"], {
        **project, "mapRef": edge, "certificatesRefs": [edge], "hostname": (anything, "*.example.com")}


def whole(env, kind, name, spec):
    """Return the complete object. Its labels and annotations are fixed."""
    compute = kind.startswith("Compute")
    annotations = {
        # Deleting the object must never remove the network itself.
        "cnrm.cloud.google.com/deletion-policy": "abandon",
        "cnrm.cloud.google.com/state-into-spec": "absent",
    }
    if compute and "projectRef" not in (spec or {}):
        annotations["cnrm.cloud.google.com/project-id"] = f"{PREFIX}-{env}-platform"
    return {
        "apiVersion": f"{'compute' if compute else 'certificatemanager'}.cnrm.cloud.google.com/v1beta1",
        "kind": kind,
        "metadata": {
            "name": name,
            "namespace": "environments",
            # The repository that made these objects first. Changing it would gain nothing, so it stays.
            "labels": {"app.kubernetes.io/managed-by": "platform-management"},
            "annotations": annotations,
        },
        **({"spec": spec} if spec else {}),
    }


def expected():
    return {(f"{env}/{file}.yaml", kind, name): whole(env, kind, name, spec)
            for env in ENVIRONMENTS for file, kind, name, spec in allowed(env)}


def misplaced(root):
    """Return every path that does not belong here."""
    wrong, known = [], belongs()
    for place, folders, files in os.walk(root):
        here = Path(place)
        if here == root:
            # Git never commits this name. In a worktree it is a file.
            folders[:], files = ([name for name in names if name != ".git"] for names in (folders, files))
        elif not folders and not files:
            # Git shows a submodule this way. Argo CD would fetch what it points to.
            wrong.append(f"{here.relative_to(root)}: an empty folder")
        for name in (*folders, *files):
            path = here / name
            if path.is_symlink() or (name in files and path.relative_to(root).as_posix() not in known):
                wrong.append(f"{path.relative_to(root)}: does not belong here. belongs() in scripts/check.py lists what does")
    return sorted(wrong)


# Python and Argo CD read the clever parts of YAML differently, so a file could show one network to this
# check and another to Argo CD. Only plain "name: value" lines, "- " lists and the line between objects are left.
PLAIN = (
    yaml.StreamStartToken, yaml.StreamEndToken, yaml.DocumentStartToken, yaml.BlockMappingStartToken,
    yaml.BlockSequenceStartToken, yaml.BlockEntryToken, yaml.BlockEndToken, yaml.KeyToken, yaml.ValueToken,
    yaml.ScalarToken,
)


class Strict(yaml.SafeLoader):
    """Refuse a file that writes the same line twice. YAML would silently keep the last one."""

    def construct_mapping(self, node, deep=False):
        keys = [key.value for key, _ in node.value if isinstance(key, yaml.ScalarNode)]
        if len(set(keys)) != len(node.value):
            raise yaml.YAMLError("the same key appears twice")
        return super().construct_mapping(node, deep)


def read(path):
    """Return the objects in one file."""
    text = path.read_bytes().decode("ascii")
    if re.search(r"[^\n -~]|\\", text) or re.search(r"^---.", text, re.M) or "+argocd:" in text:
        raise ValueError("a hidden character, a backslash, text after ---, or a note that Argo CD obeys")
    for token in yaml.scan(text):
        if not isinstance(token, PLAIN) or getattr(token, "value", "") == "<<":
            raise ValueError(f"line {token.start_mark.line + 1}: only plain 'name: value' lines and '- ' lists belong here")
    return list(yaml.load_all(text, Strict))


def load(root):
    """Return (file, object) for every object. A folder that is not there yet has none."""
    found = []
    for folder in ENVIRONMENTS:
        for path in sorted((root / folder).glob("*")):
            file = path.relative_to(root).as_posix()
            try:
                found += [(file, doc) for doc in read(path)]
            except (ValueError, yaml.YAMLError) as error:
                raise ValueError(f"{file}: {error}") from None
    return found


def difference(have, want, place=""):
    """Return the first thing that is wrong, or nothing."""
    if isinstance(want, tuple):
        # A line that can change can also be left out, unless its rule needs it.
        problem = want[0](have)
        return problem and f"{place[1:]} {problem}"
    if isinstance(want, dict) and isinstance(have, dict):
        for key in (*have, *want):
            if key not in want:
                return f"{place[1:]}.{key} is not a line that scripts/check.py allows".lstrip(".")
            if problem := difference(have.get(key), want[key], f"{place}.{key}"):
                return problem
        return None
    if isinstance(want, list) and isinstance(have, list) and len(want) == len(have):
        return next(filter(None, map(difference, have, want, [place] * len(want))), None)
    if type(have) is type(want) and have == want:
        return None
    return f"{place[1:] or 'the object'} should be {example(want)!r}"


def contents(root, folders):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for folder in folders for path in (root / folder).rglob("*") if path.is_file()}


def problems(root, before=None):
    if wrong := misplaced(root):
        return wrong
    try:
        found = load(root)
    except ValueError as error:
        return [str(error)]
    known, seen, used, machines, addresses = expected(), set(), [], {}, []
    elsewhere = [("the management cluster", cidr) for cidr in MANAGEMENT]
    elsewhere += [(f"the {env} control plane", cidr) for env, cidr in ENVIRONMENTS.items()]
    for owner, cidr in elsewhere:
        if problem := private(cidr):
            return [f"scripts/check.py: {owner}: {cidr} {problem}"]
        new = IPv4Network(cidr)
        wrong += [f"scripts/check.py: {owner}: {new} overlaps {old}, which belongs to {other}"
                  for other, old in used if new.overlaps(old)]
        used.append((owner, new))
    for file, doc in found:
        try:
            key = file, str(doc["kind"]), str(doc["metadata"]["name"])
        except (KeyError, TypeError):
            wrong.append(f"{file}: an object is not complete")
            continue
        title = f"{file}: {key[1]} {key[2]}"
        if key not in known:
            wrong.append(f"{title} is not on the allowed list in scripts/check.py")
        elif problem := difference(doc, known[key]):
            wrong.append(f"{title}: {problem}")
        elif key in seen:
            wrong.append(f"{title} is here twice")
        elif key[1] == "ComputeSubnetwork":
            if "secondaryIpRange" in doc["spec"]:
                machines[file.split("/")[0]] = IPv4Network(doc["spec"]["ipCidrRange"])
            for row in (doc["spec"], *doc["spec"].get("secondaryIpRange", [])):
                new = IPv4Network(row["ipCidrRange"])
                wrong += [f"{title}: {new} overlaps {old}, which belongs to {owner}"
                          for owner, old in used if new.overlaps(old)]
                used.append((key[2], new))
        elif key[1] == "ComputeAddress" and "address" in doc["spec"]:
            addresses.append((file.split("/")[0], title, IPv4Address(doc["spec"]["address"])))
        seen.add(key)
    for env, title, address in addresses:
        # Google keeps the first two and the last two addresses of a range for itself.
        if env not in machines or address not in list(machines[env])[2:-2]:
            wrong.append(f"{title}: {address} is not a free address among the machines of {env}")
    # The first pull request has nothing to compare with.
    if before and any((before / folder).is_dir() for folder in ENVIRONMENTS):
        if all(contents(root, places) != contents(before, places) for places in (ENVIRONMENTS, ("scripts", ".github"))):
            wrong.append("scripts/ or .github/ and the network files changed together. Use two pull requests, "
                         "so the change to what runs is read by itself")
    return wrong


def example(want):
    """Return an allowed object with its example values filled in."""
    if isinstance(want, tuple):
        return want[1]
    if isinstance(want, dict):
        return {key: example(value) for key, value in want.items()}
    return [example(value) for value in want] if isinstance(want, list) else want


def sample(root):
    """Write a whole made-up copy, so these tests do not depend on today's files."""
    objects = {}
    for (file, _, _), want in expected().items():
        objects.setdefault(file, []).append(yaml.safe_dump(example(want), sort_keys=False, width=999))
    for name in belongs():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("---\n".join(objects.get(name, [])))


DEV, STAGING, EDGE = "dev/network.yaml", "staging/network.yaml", "prod/edge.yaml"
SEND, RECEIVE = "dev/connection.yaml", "shared/connection.yaml"
LABEL = "app.kubernetes.io/managed-by: platform-management\n"
ABANDON = "cnrm.cloud.google.com/deletion-policy: abandon\n"
STATE = "cnrm.cloud.google.com/state-into-spec: absent\n"
PROJECT = f"cnrm.cloud.google.com/project-id: {PREFIX}-dev-platform\n"
HEALTH = "  sourceRanges:\n  - 35.191.0.0/16\n  - 130.211.0.0/22\n"
# Each case edits one file and must be refused.
MISTAKES = {
    # Something that is not on the list.
    "a kind that is not on the list": (DEV, "kind: ComputeRouter\n", "kind: ComputeRoute\n"),
    "a project attachment": (DEV, "kind: ComputeSharedVPCHostProject", "kind: ComputeSharedVPCServiceProject"),
    "a grant": (DEV, "kind: ComputeRouter\n", "kind: IAMPolicyMember\n"),
    "a list that hides objects": (DEV, "kind: ComputeRouter\n", "kind: List\n"),
    "another version of a kind": (DEV, "/v1beta1", "/v1alpha1"),
    "a name that is not on the list": (DEV, "name: dev-router\n  namespace", "name: dev-router-2\n  namespace"),
    "production's public name changed": (EDGE, "name: prod-edge\n  namespace", "name: prod-front\n  namespace"),
    "another environment's object": (DEV, "name: dev-vpc\n  namespace", "name: staging-vpc\n  namespace"),
    "another namespace": (DEV, "namespace: environments", "namespace: platform-access"),
    "no namespace": (DEV, "  namespace: environments\n", ""),
    # The marks.
    "no abandon mark": (DEV, "    " + ABANDON, ""),
    "a delete mark": (DEV, ABANDON, ABANDON.replace("abandon", "delete")),
    "no state mark": (DEV, "    " + STATE, ""),
    "another state mark": (DEV, STATE, STATE.replace("absent", "merge")),
    "no project": (DEV, "    " + PROJECT, ""),
    "another environment's project": (DEV, PROJECT, PROJECT.replace("-dev-", "-prod-")),
    "a project mark where the spec names it": (
        EDGE, STATE + "spec:\n  projectRef:", STATE + f"    cnrm.cloud.google.com/project-id: {PREFIX}-prod-platform\nspec:\n  projectRef:"),
    "another label value": (DEV, LABEL, LABEL.replace("management\n", "network\n")),
    "no label": (DEV, "  labels:\n    " + LABEL, ""),
    "an Argo CD hook": (DEV, ABANDON, ABANDON + "    argocd.argoproj.io/hook: PreSync\n"),
    "an Argo CD sync option": (DEV, ABANDON, ABANDON + "    argocd.argoproj.io/sync-options: Replace=true\n"),
    # Ranges.
    "a public range": (DEV, "ipCidrRange: 10.0.0.0/24", "ipCidrRange: 8.8.8.0/24"),
    "every address": (DEV, "ipCidrRange: 10.0.0.0/24", "ipCidrRange: 0.0.0.0/0"),
    "a range that is only partly private": (DEV, "ipCidrRange: 10.0.0.0/24", "ipCidrRange: 192.168.0.0/15"),
    "a public pod range": (DEV, "ipCidrRange: 10.1.0.0/24", "ipCidrRange: 100.64.0.0/24"),
    "not a range": (DEV, "ipCidrRange: 10.0.0.0/24", "ipCidrRange: 10.0.0.1/24"),
    "a number for a range": (DEV, "ipCidrRange: 10.0.0.0/24", "ipCidrRange: 167772160"),
    "no range": (DEV, "  ipCidrRange: 10.0.0.0/24\n", ""),
    "another environment's range": (DEV, "ipCidrRange: 10.0.0.0/24", "ipCidrRange: 10.10.0.0/24"),
    "a range that covers another environment's": (DEV, "ipCidrRange: 10.1.0.0/24", "ipCidrRange: 10.16.0.0/12"),
    "the management cluster's range": (DEV, "ipCidrRange: 10.0.0.0/24", "ipCidrRange: 10.240.0.0/28"),
    "a control plane's range": (DEV, "ipCidrRange: 10.2.0.0/24", "ipCidrRange: 172.27.0.0/16"),
    "two ranges that overlap inside one environment": (DEV, "ipCidrRange: 10.2.0.0/24", "ipCidrRange: 10.1.0.0/25"),
    "a range name the cluster does not know": (DEV, "rangeName: pods", "rangeName: pod"),
    "a subnet in every region": (DEV, "autoCreateSubnetworks: false", "autoCreateSubnetworks: true"),
    "a number for no": (DEV, "autoCreateSubnetworks: false", "autoCreateSubnetworks: 0"),
    # The firewall rule.
    "a firewall open to everybody": (DEV, "35.191.0.0/16", "0.0.0.0/0"),
    "a firewall open to one more address": (DEV, HEALTH, HEALTH + "  - 203.0.113.7/32\n"),
    "a firewall with no source": (DEV, HEALTH, ""),
    "a firewall with an empty source": (DEV, HEALTH, "  sourceRanges:\n"),
    "a firewall open to a tag": (DEV, HEALTH, HEALTH + "  sourceTags:\n  - x\n"),
    "a firewall for traffic going out": (DEV, "direction: INGRESS", "direction: EGRESS"),
    "a firewall for every machine": (DEV, "  targetServiceAccounts:\n  - name: gke-dev-nodes\n", ""),
    "a firewall for every protocol": (DEV, "protocol: tcp", "protocol: all"),
    "a firewall for every port": (DEV, "    ports:\n    - '8080'\n", ""),
    "a firewall for a span of ports": (DEV, "'8080'", "0-65535"),
    "a port that Python and Kubernetes read differently": (DEV, "'8080'", "1:30"),
    # References.
    "another environment's network": (DEV, "    name: dev-vpc\n", "    name: prod-vpc\n"),
    "another environment's router": (DEV, "    name: dev-router\n", "    name: prod-router\n"),
    "another environment's machines": (DEV, "- name: gke-dev-nodes", "- name: gke-prod-nodes"),
    "a network by address": (DEV, "    name: dev-vpc\n", f"    external: projects/{PREFIX}-prod-platform/global/networks/prod-vpc\n"),
    "a hidden Google name": (DEV, "spec:\n", "spec:\n  resourceID: prod-vpc\n"),
    "a certificate in another environment": (EDGE, f"name: {PREFIX}-prod-platform", f"name: {PREFIX}-staging-platform"),
    "a certificate proved by another record": (EDGE, "    dnsAuthorizationsRefs:\n    - name: prod-edge", "    dnsAuthorizationsRefs:\n    - name: dev-edge"),
    "another certificate": (EDGE, "  certificatesRefs:\n  - name: prod-edge", "  certificatesRefs:\n  - name: other"),
    "another certificate map": (EDGE, "  mapRef:\n    name: prod-edge", "  mapRef:\n    name: other"),
    # The private connection.
    "an address of another environment": (SEND, "address: 10.0.0.100", "address: 10.10.0.100"),
    "a pod's address": (SEND, "address: 10.0.0.100", "address: 10.1.0.100"),
    "an address that Google keeps": (SEND, "address: 10.0.0.100", "address: 10.0.0.1"),
    "no address, so Google picks one": (SEND, "  address: 10.0.0.100\n", ""),
    "a public address for the connection": (SEND, "addressType: INTERNAL", "addressType: EXTERNAL"),
    "a connection to another receiver": (SEND, "name: shared-receiver", "name: other-receiver"),
    "a connection by address to somebody else": (
        SEND, "      name: shared-receiver", "      external: projects/somebody/regions/us-central1/serviceAttachments/x"),
    "a connection that uses another environment's address": (SEND, f"{PREFIX}-dev-platform/regions", f"{PREFIX}-prod-platform/regions"),
    "a connection that is a load balancer": (SEND, "loadBalancingScheme: ''", "loadBalancingScheme: INTERNAL"),
    "a connection from every region": (SEND, "  loadBalancingScheme: ''\n", "  loadBalancingScheme: ''\n  allowPscGlobalAccess: true\n"),
    "a receiver open to everybody": (RECEIVE, "ACCEPT_MANUAL", "ACCEPT_AUTOMATIC"),
    "one more sender": (RECEIVE, "  natSubnets:\n", "  - projectRef:\n      external: projects/somebody\n    connectionLimit: 1\n  natSubnets:\n"),
    "another sender": (RECEIVE, f"name: {PREFIX}-staging-platform", f"name: {PREFIX}-mgmt"),
    "a sender with more connections": (RECEIVE, "connectionLimit: 1", "connectionLimit: 10"),
    "another thing behind the receiver": (RECEIVE, "forwardingRules/a0123456789", "targetPools/a0123456789"),
    "another environment's load balancer": (RECEIVE, f"{PREFIX}-shared-platform/regions", f"{PREFIX}-prod-platform/regions"),
    "a range for the connection that is in use": (RECEIVE, "ipCidrRange: 10.33.0.0/24", "ipCidrRange: 10.31.0.0/24"),
    "an ordinary range for the connection": (RECEIVE, "  purpose: PRIVATE_SERVICE_CONNECT\n", ""),
    "machines in the connection's range": (DEV, "ipCidrRange: 10.0.0.0/24", "ipCidrRange: 10.33.0.0/25"),
    # How the file is written.
    "a line twice": (DEV, "  autoCreateSubnetworks: false\n", "  autoCreateSubnetworks: true\n  autoCreateSubnetworks: false\n"),
    "not YAML": (DEV, "spec:", "spec: ["),
    "an empty object": (DEV, "---", "---\n---"),
    # Python and Argo CD read each of these differently, or Argo CD skips the file.
    "lines merged in": (DEV, "spec:\n", "spec:\n  <<:\n    resourceID: x\n"),
    "a value in braces": (DEV, "networkRef:\n    name: dev-vpc", "networkRef: {name: dev-vpc}"),
    "a list in brackets": (DEV, HEALTH, "  sourceRanges: [35.191.0.0/16, 130.211.0.0/22]\n"),
    "a value by reference": (DEV, "direction: INGRESS", "direction: &x INGRESS"),
    "a tag": (DEV, "direction: INGRESS", "direction: !!str INGRESS"),
    "a backslash, which Argo CD may refuse": (DEV, "35.191.0.0/16", '"35.191.0.0\\/16"'),
    "an early end": (DEV, "---", "...\n---"),
    "text after the line between objects": (DEV, "---", "--- # x"),
    "a note that Argo CD obeys": (DEV, "\nspec:", "\n# +argocd:skip-file-rendering\nspec:"),
    "a hidden character": (DEV, "apiVersion", "\ufeffapiVersion"),
    "a hidden line": (DEV, "spec:", "# x\rkind: List\nspec:"),
    "an old Mac line end, which hides the next object": (DEV, "\n---\n", "\r---\n"),
}
# Each case is an ordinary change and must pass.
ORDINARY = {
    "a larger range": (DEV, "10.0.0.0/24", "10.0.0.0/20"),
    "one more port": (DEV, "    - '8080'\n", "    - '8080'\n    - '9090'\n"),
    "one health check range": (DEV, "  - 130.211.0.0/22\n", ""),
    "more connection logs": (DEV, "ERRORS_ONLY", "ALL"),
    "a web firewall rule that starts to refuse": (EDGE, "    preview: true\n", ""),
    "another web firewall rule": (EDGE, "  rule:\n", "  rule:\n  - action: deny(403)\n    priority: 2\n    match:\n      config:\n        srcIpRanges:\n        - '*'\n"),
    "another public domain": (EDGE, "example.com", "example.org"),
    "a comment": (DEV, "spec:\n", "# Why this is here.\nspec:\n"),
    "another address for the connection": (SEND, "address: 10.0.0.100", "address: 10.0.0.250"),
    "another load balancer in front of the receiver": (RECEIVE, "a0123456789", "a9876543210"),
}


def self_test():
    global RECEIVER
    failed = []
    # The command itself must fail too. It knows this copy's own environments, so this comes first.
    with tempfile.TemporaryDirectory() as temporary:
        sample(Path(temporary))
        for path in Path(temporary).glob("*/network.yaml"):
            path.write_text(path.read_text().replace("35.191.0.0/16", "0.0.0.0/0"))
        done = subprocess.run([sys.executable, __file__, "--root", temporary], capture_output=True, text=True)
        assert done.returncode == 1 and "sourceRanges" in done.stdout, done
    # Made-up environments and ranges, like the made-up files, so a copy with others can run this too.
    ENVIRONMENTS.clear()
    ENVIRONMENTS.update(dev="172.28.255.240/28", staging="172.29.255.240/28", prod="172.27.255.240/28", shared="172.26.255.240/28")
    PUBLIC[:], MANAGEMENT[:], SENDERS[:], RECEIVER = ["prod"], ["10.240.0.0/24"], ["dev", "staging"], "shared"

    def result(change, before=None):
        with tempfile.TemporaryDirectory() as temporary:
            copy = Path(temporary)
            sample(copy)
            change(copy)
            return problems(copy, before)

    def refused(title, change, before=None):
        if not result(change, before):
            failed.append(title)

    def edit(name, old, new):
        def change(copy):
            text = (copy / name).read_text()
            assert old in text, f"{name} has no {old!r}"
            (copy / name).write_bytes(text.replace(old, new).encode())
        return change

    def add(name):
        def change(copy):
            (copy / name).parent.mkdir(parents=True, exist_ok=True)
            (copy / name).write_text("")
        return change

    def link(copy):
        (copy / DEV).rename(copy / "NOTICE")
        (copy / DEV).symlink_to("../NOTICE")

    def swap(copy):
        (copy / "dev").rename(copy / "x")
        (copy / "staging").rename(copy / "dev")
        (copy / "x").rename(copy / "staging")

    def move(copy):
        (copy / EDGE).rename(copy / "prod/network.yaml")

    for title, case in MISTAKES.items():
        refused(title, edit(*case))
    for title, case in ORDINARY.items():
        assert not (wrong := result(edit(*case))), (title, wrong)
    for name in ("dev/extra.yaml", "dev/edge.yaml", "prod/connection.yaml", "dev/extra.json", "dev/.argocd-source.yaml", "prod/more/extra.yaml",
                 "mgmt/network.yaml", "Scripts/argparse.py", "scripts/yaml/__init__.py", "pip.py", ".gitmodules",
                 "scripts/__pycache__/check.cpython-313.pyc", ".gitattributes", ".github/workflows/other.yml"):
        refused(name, add(name))
    refused("two folders swapped", swap)
    refused("an object in the wrong file", move)
    refused("a YAML directive", lambda copy: (copy / DEV).write_text("%YAML 1.1\n---\n" + (copy / DEV).read_text()))
    refused("one object twice", lambda copy: (copy / DEV).write_text(
        (copy / DEV).read_text() + "---\n" + (copy / DEV).read_text().split("---\n")[0]))
    refused("a submodule", lambda copy: (copy / DEV).unlink())
    refused("a linked file", link)
    with tempfile.TemporaryDirectory() as temporary:
        now, new = Path(temporary) / "now", Path(temporary) / "new"
        sample(now)
        sample(new)
        assert not problems(new, now), problems(new, now)
        # A script alone, network files alone and the first pull request must pass. Both together must not.
        (new / "scripts/check.py").write_text("# changed\n")
        assert not problems(new, now), problems(new, now)
        assert not problems(new, Path(temporary) / "empty")
        network = edit(DEV, "10.0.0.0/24", "10.0.0.0/20")
        assert not result(network, now)
        for name in ("scripts/check.py", ".github/workflows/check.yml", ".github/CODEOWNERS"):
            refused(f"{name} and a network in one pull request", lambda copy: (
                network(copy), (copy / name).write_text("# changed\n")), now)
    # The lists at the top can hold a mistake too.
    good = dict(ENVIRONMENTS)
    for title, change in (("two control planes with one range", {"dev": good["prod"]}),
                          ("a control plane in the management cluster's range", {"dev": "10.240.0.0/28"}),
                          ("a control plane with public addresses", {"dev": "8.8.8.0/28"})):
        ENVIRONMENTS.update(good | change)
        refused(title, lambda copy: None)
    ENVIRONMENTS.update(good)
    assert not result(lambda copy: None)
    del ENVIRONMENTS["prod"]
    refused("a public address for an environment that is gone", add(EDGE))
    print("Known mistakes that were NOT refused:", failed or "none")
    return bool(failed)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--root", type=Path, default=ROOT)
    cli.add_argument("--before", type=Path)
    cli.add_argument("--self-test", action="store_true")
    args = cli.parse_args()
    if args.self_test:
        sys.exit(self_test())
    found = problems(args.root, args.before)
    print("\n".join(found) or "Every file describes only networking on the allowed list.")
    sys.exit(bool(found))
