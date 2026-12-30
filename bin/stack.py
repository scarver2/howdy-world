#!/usr/bin/env python3
# bin/stack.py
"""Read-only planner for merging selected layers of a GitHub native PR stack.

Every external command is a read. Nothing here can merge, push, retarget or
regroup, and no Git command is run directly.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from urllib.parse import quote

STACK_API_VERSION = "2026-03-10"
TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
DEPENDABOT = "dependabot[bot]"
# GitHub itself treats these conclusions as passing.
PASSING = {"SUCCESS", "SKIPPED", "NEUTRAL"}


class Refusal(Exception):
    """No trustworthy plan can be shown."""
    exit_code = 4


class InvalidConfiguration(Refusal):
    exit_code = 2


class MissingPrerequisite(Refusal):
    exit_code = 3


# --- GitHub reads ---------------------------------------------------------

def command(*args):
    try:
        result = subprocess.run(args, text=True, capture_output=True, check=False)
    except (FileNotFoundError, PermissionError) as exc:
        raise MissingPrerequisite(f"Required executable {args[0]} is unavailable") from exc
    if result.returncode:
        # Do not repeat its output, which may contain sensitive data.
        what = args[-1] if args[:3] == ("gh", "api", "-H") else " ".join(args[:3])
        raise Refusal(f"'{what}' failed (exit {result.returncode}); "
                      "check the PR, your GitHub access and the network")
    return result.stdout.strip()


def rest(path, *options):
    """GET one REST path. Never add -f, -F or --input: gh would send a POST."""
    return command("gh", "api", "-H", "Accept: application/vnd.github+json",
                   "-H", f"X-GitHub-Api-Version: {STACK_API_VERSION}", *options, path)


def rest_rows(path, projection):
    return [json.loads(row) for row in
            rest(path, "--paginate", "--jq", projection).splitlines()]


def graphql(repository, number, fields, cursor=None):
    """Read fields of one PR. GraphQL uses POST, but this is always a query."""
    owner, name = repository.split("/")
    declare = ", $cursor: String" if "$cursor" in fields else ""
    query = (f"query($owner: String!, $name: String!, $number: Int!{declare}) {{"
             " repository(owner: $owner, name: $name) { pullRequest(number: $number) {"
             f" number headRefOid baseRefOid {fields} }} }} }}")
    args = ["gh", "api", "graphql", "-f", f"query={query}", "-f", f"owner={owner}",
            "-f", f"name={name}", "-F", f"number={number}"]
    if cursor is not None:
        args += ["-f", f"cursor={cursor}"]
    result = json.loads(command(*args))
    pr = result["data"]["repository"]["pullRequest"]
    if result.get("errors") or not pr or pr["number"] != number:
        raise Refusal(f"PR #{number}: incomplete response from GitHub")
    return pr


def read_all(repository, pr, fields, locate):
    """Read every page of one connection, and prove the PR did not move meanwhile."""
    items, cursor, total = [], None, None
    while True:
        page = graphql(repository, pr["number"], fields, cursor)
        if any(page[key] != pr[key] for key in ("headRefOid", "baseRefOid")):
            raise Refusal(f"PR #{pr['number']} changed while it was being read; run the plan again")
        connection = locate(page)
        if connection is None:
            return []
        if total not in (None, connection["totalCount"]):
            raise Refusal(f"PR #{pr['number']} changed while it was being read; run the plan again")
        total = connection["totalCount"]
        items += connection["nodes"]
        info = connection["pageInfo"]
        if info["hasNextPage"] is False:
            break
        if not info["endCursor"] or info["endCursor"] == cursor:
            raise Refusal(f"PR #{pr['number']}: GitHub returned an incomplete list")
        cursor = info["endCursor"]
    if len(items) != total:
        raise Refusal(f"PR #{pr['number']}: GitHub returned an incomplete list")
    return items


PAGE = "totalCount pageInfo { hasNextPage endCursor }"
PR_FIELDS = """headRefName baseRefName state isDraft isCrossRepository title body
  reviewDecision mergeStateStatus mergeable author { login ... on Node { id } }
  headRef { target { oid } } baseRef { target { oid } refUpdateRule { requiresLinearHistory } }
  labels(first: 100) { nodes { name } }
  mergeQueueEntry { id } autoMergeRequest(includeStack: true) { enabledAt }"""
# A plan reports what these mean for the merge as blockers, and leaves the raw values out.
JUDGED_FIELDS = ("isDraft", "hold", "reviewDecision", "mergeQueueEntry", "autoMergeRequest",
                 "mergeable", "mergeStateStatus", "author")
REVIEW_FIELDS = f"""reviews(first: 100, after: $cursor) {{ {PAGE} nodes {{
  state authorAssociation submittedAt commit {{ oid }} author {{ login ... on Node {{ id }} }} }} }}"""
COMMIT_FIELDS = f"""commits(first: 50, after: $cursor) {{ {PAGE} nodes {{ commit {{ oid
  authors(first: 100) {{ totalCount nodes {{ user {{ login id }} }} }}
  committer {{ email user {{ login id }} }} signature {{ isValid wasSignedByGitHub }} }} }} }}"""
CHECK_FIELDS = f"""commits(last: 1) {{ nodes {{ commit {{ oid statusCheckRollup {{
  contexts(first: 100, after: $cursor) {{ {PAGE} nodes {{ __typename
    ... on CheckRun {{ name status conclusion }}
    ... on StatusContext {{ context state }} }} }} }} }} }} }}"""


def read_pr(repository, layer, judge_holds):
    """Read one layer and require it to match the stack and the live branch tips."""
    number = layer["number"]
    pr = graphql(repository, number, PR_FIELDS)
    if pr["isCrossRepository"] is not False:
        raise InvalidConfiguration(f"PR #{number} comes from another repository")
    if pr["state"] != "OPEN":
        raise Refusal(f"PR #{number} is not open")
    if ((pr["headRefName"], pr["baseRefName"], pr["headRefOid"], pr["baseRefOid"])
            != (layer["branch"], layer["base"], layer["head_sha"], layer["base_sha"])):
        raise Refusal(f"PR #{number} differs from the stack GitHub reports; run the plan again")
    for ref in ("headRef", "baseRef"):
        if pr[ref] is None:
            raise Refusal(f"PR #{number}: branch {pr[ref + 'Name']} no longer exists")
    if pr["headRef"]["target"]["oid"] != pr["headRefOid"]:
        raise Refusal(f"PR #{number}: branch {pr['headRefName']} moved; run the plan again")
    # Keep only the decision, never the text it came from.
    title, labels, body = pr.pop("title"), pr.pop("labels"), pr.pop("body")
    pr["hold"] = has_hold(title, [label["name"] for label in labels["nodes"]], body) if judge_holds else False
    return pr


def read_checks(repository, pr):
    def locate(page):
        commit = page["commits"]["nodes"][0]["commit"]
        if commit["oid"] != pr["headRefOid"]:
            raise Refusal(f"PR #{pr['number']}: checks belong to another commit")
        return (commit["statusCheckRollup"] or {}).get("contexts")
    checks = [{"name": check["name"], "result": check["conclusion"]
               if check["status"] == "COMPLETED" else check["status"]}
              if check["__typename"] == "CheckRun" else
              {"name": check["context"], "result": check["state"]}
              for check in read_all(repository, pr, CHECK_FIELDS, locate)]
    return sorted(checks, key=lambda check: (check["name"], str(check["result"])))


def discover_stack(repository, number=None, anchor=None):
    """Read the one native stack that is named, or that contains the anchor PR."""
    if number is None:
        if anchor is None:
            # gh finds the current branch's PR; it must belong to this repository.
            current = json.loads(command("gh", "pr", "view", "--json", "number,url"))
            anchor = current["number"]
            if not current["url"].casefold().endswith(f"/{repository}/pull/{anchor}".casefold()):
                raise Refusal("The current branch's PR belongs to another repository")
        numbers = rest_rows(f"repos/{repository}/stacks?pull_request={anchor}&per_page=100",
                            ".[] | .number")
        if not numbers:
            raise Refusal(f"PR #{anchor} is not in a native stack")
        if len(numbers) > 1:
            raise InvalidConfiguration(f"PR #{anchor} is in more than one native stack")
        number = numbers[0]
    native = json.loads(rest(f"repos/{repository}/stacks/{number}"))
    if native["number"] != number or native["open"] is not True:
        raise Refusal(f"Stack #{number} is closed or is not the one requested")
    layers = [{"number": pr["number"], "branch": pr["head"]["ref"], "base": pr["base"]["ref"],
               "head_sha": pr["head"]["sha"], "base_sha": pr["base"]["sha"]}
              for pr in native["pull_requests"]]
    validate_chain(native["base"]["ref"], layers)
    if anchor is not None and anchor not in [layer["number"] for layer in layers]:
        raise InvalidConfiguration(f"PR #{anchor} is not in stack #{number}")
    return {"number": number, "trunk": native["base"]["ref"], "layers": layers}


def read_policy(repository, branch, classic_rule):
    """Combine a branch's rulesets with its classic protection, which GitHub reports apart."""
    path = quote(branch, safe="")
    data = json.loads(rest(f"repos/{repository}/branches/{path}", "--jq",
                           "{name, protected, classic: .protection.enabled}"))
    if data["name"] != branch or type(data["protected"]) is not bool:
        raise Refusal(f"Unable to read the protection of {branch}")
    rules = rest_rows(f"repos/{repository}/rules/branches/{path}?per_page=100", ".[]")
    methods = {"merge", "squash", "rebase"}
    # Linear history is the only classic setting that forbids a merge method.
    linear = (classic_rule or {}).get("requiresLinearHistory")
    if linear is True:
        methods -= {"merge"}
    known = data["classic"] is False or type(linear) is bool
    for rule in rules:
        if rule["type"] == "required_linear_history":
            methods -= {"merge"}
        elif rule["type"] == "pull_request":
            methods &= set((rule.get("parameters") or {}).get("allowed_merge_methods") or methods)
    return {"protected": data["protected"], "rules": sorted({rule["type"] for rule in rules}),
            "merge_methods": sorted(methods) if known else None}


# --- Stack topology -------------------------------------------------------

def validate_chain(trunk, layers):
    numbers = [layer["number"] for layer in layers]
    names = [trunk] + [layer["branch"] for layer in layers]
    if not layers or len(set(numbers)) != len(numbers) or len(set(names)) != len(names):
        raise InvalidConfiguration("The stack is empty or repeats a PR or branch")
    for below, layer in zip([None] + layers, layers):
        if layer["base"] != (below["branch"] if below else trunk):
            raise InvalidConfiguration(f"PR #{layer['number']} is not based on the layer below it")
        if below and layer["base_sha"] != below["head_sha"]:
            raise Refusal(f"PR #{layer['number']}: recorded base differs from the head of "
                          f"{below['branch']}; restack the branch on it and push")


def validate_open_prs(repository, layers, open_prs):
    """Refuse PRs outside the stack that depend on, or share, one of its branches."""
    members = {layer["number"]: layer for layer in layers}
    branches = {layer["branch"] for layer in layers}
    seen = set()
    for pr in open_prs:
        number, head, base = pr["number"], pr["head"], pr["base"]
        # GitHub reports no head repository once a fork is deleted.
        local = pr["head_repo"] is None or pr["head_repo"].casefold() == repository.casefold()
        if number in members:
            seen.add(number)
            if (head, base, local) != (members[number]["branch"], members[number]["base"], True):
                raise Refusal(f"PR #{number} changed while it was being read; run the plan again")
        elif base in branches:
            raise InvalidConfiguration(f"PR #{number} is outside the stack but based on {base}")
        elif local and head in branches | {layers[0]["base"]}:
            raise InvalidConfiguration(f"PR #{number} is outside the stack but shares branch {head}")
    if seen != set(members):
        raise Refusal("A stack member is missing from the open PRs; run the plan again")


def select(numbers, only=None, through=None, start=None, end=None):
    requested = only or ([through] if through is not None else [start, end])
    if any(n not in numbers for n in requested):
        raise InvalidConfiguration("Selection contains a PR outside the stack")
    if only:
        if len(only) != len(set(only)):
            raise InvalidConfiguration("Duplicate PR selection")
        return [n for n in numbers if n in only]
    if through is not None:
        return numbers[:numbers.index(through) + 1]
    a, b = numbers.index(start), numbers.index(end)
    if a > b:
        raise InvalidConfiguration("--from must precede --to")
    return numbers[a:b + 1]


def topology(trunk, layers, selected):
    """Show each merge, bottom-up, and the chain that remains after it."""
    def entries(rows):
        return [{key: row[key] for key in ("number", "branch", "base")} for row in rows]

    current = before = entries(layers)
    stages = []
    for number in selected:
        index = [entry["number"] for entry in current].index(number)
        target = current[index]
        after = entries(current[:index] + current[index + 1:])
        retarget = []
        if index < len(after):
            after[index]["base"] = target["base"]
            retarget.append({"number": after[index]["number"], "base": target["base"]})
        stages.append({"number": number, "configured_base": target["base"], "after": after,
                       "retarget": retarget,
                       "possible_repairs": [entry["number"] for entry in after[index:]]})
        current = after
    original = {entry["number"]: entry["base"] for entry in before}
    # This includes layers that are selected for a later merge.
    repairs = {number for stage in stages for number in stage["possible_repairs"]}
    return {"before": before, "after": current, "stages": stages,
            "retarget": [{"number": entry["number"], "base": entry["base"]} for entry in current
                         if entry["base"] != original[entry["number"]]],
            "repairs": [entry["number"] for entry in before if entry["number"] in repairs]}


# --- What would block a live merge ----------------------------------------

def body_has_hold(body):
    """Recognize explicit, documented body-line holds, not arbitrary prose.

    Treat Markdown headings, lists, task markers, emphasis and safety icons
    as presentation. Ordinary quotes and code examples are not directives,
    but a GitHub alert may contain an explicit hold.
    """
    fence = None
    alert = False
    paragraph = False
    items = []  # Text columns of the open list items, outermost first.
    # Cap nesting before repeatedly testing a suffix for a thematic break.
    # A pathologically nested description is ambiguous; refuse, not guess.
    nesting_limit = 64
    list_prefix = re.compile(r" {0,3}(?:[-*+]|([0-9]{1,9})[.)]) {1,4}(?! )")
    thematic_break = re.compile(r" *([-*_])(?: *\1){2,} *")
    for line in body.splitlines():
        quote = re.match(r"^ {0,3}>[ \t]?(.*)$", line)
        if alert:
            if quote:
                line = quote.group(1)
            else:
                # An alert's code block cannot hide a later unquoted hold.
                alert = False
                fence = None
                items = []
                paragraph = False
        elif fence is None and quote:
            alert = bool(re.fullmatch(r"\[!(?:NOTE|TIP|IMPORTANT|WARNING|CAUTION)\][ \t]*",
                                      quote.group(1), re.IGNORECASE))
            items = []
            paragraph = False
            continue

        # Measure indentation from the enclosing list item's text. A line that is still
        # indented by four or more is code unless it continues a paragraph.
        line = line.expandtabs(4)
        if not line.strip():
            paragraph = False
            continue
        while items and len(line) - len(line.lstrip()) < items[-1]:
            items.pop()
            fence = None  # Leaving an item also ends its code block.
            paragraph = False  # And the paragraph within that item.
        line = line[items[-1] if items else 0:]

        # A list marker may introduce a fenced block on the same line.
        # Consume valid list prefixes before looking for a fence, but never
        # interpret code inside an already open fence as a list.
        item = False
        literal_prefix = False
        if fence is None:
            while not thematic_break.fullmatch(line):
                prefix = list_prefix.match(line)
                if not prefix:
                    break
                # Only ordered lists starting at 1 can interrupt a paragraph.
                # Otherwise the marker and its apparent fence are paragraph
                # text, and cannot hide a later explicit hold.
                if paragraph and prefix.group(1) is not None and int(prefix.group(1)) != 1:
                    literal_prefix = True
                    break
                if len(items) >= nesting_limit:
                    raise Refusal("PR description exceeds supported list nesting; simplify the description")
                items.append((items[-1] if items else 0) + prefix.end())
                line = line[prefix.end():]
                item = True
                paragraph = False

        # As on GitHub, backtick fence info cannot contain a backtick and a
        # closing fence cannot contain a language name or other text.
        delimiter = re.match(r"^ {0,3}(`{3,}(?=[^`]*$)|~{3,})(.*)$", line)
        if delimiter:
            marker = delimiter.group(1)
            if fence is None:
                fence = marker
            elif (marker[0] == fence[0] and len(marker) >= len(fence)
                  and not delimiter.group(2).strip()):
                fence = None
            paragraph = False
            continue
        if fence:
            continue
        if thematic_break.fullmatch(line) or (paragraph and re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", line)):
            paragraph = False
            continue

        # In a paragraph, indented text cannot start an indented code block.
        # Heading-wrapped or literal list markers are only presentation for
        # hold matching: they must never alter the actual fence/list state.
        heading = re.match(r"^ {0,3}#{1,6}(?:[ \t]+|$)", line)
        marker = line[heading.end():] if heading else (
            line.lstrip() if paragraph else re.sub(r"^ {0,3}", "", line))
        if heading or literal_prefix:
            prefix = re.match(r"(?:[-*+]|[0-9]{1,9}[.)])[ \t]+", marker) if heading else list_prefix.match(marker)
            if prefix:
                marker = marker[prefix.end():]
                item = True
        paragraph = bool(line.strip()) and not heading and (paragraph or not line.startswith("    "))
        if item:
            marker = re.sub(r"^\[[ xX]\][ \t]+", "", marker)
        marker = re.sub(r"^[*_]*(?:(?:⛔|🚫|⚠)\ufe0f?[ \t]*)?[*_\[]*", "", marker).casefold()
        hold = r"(?:merge[- ]hold|hold|held|on[- ]hold)"
        directive = (r"(?:please,?[ \t]+[*_]*)?do[- ]not[- ]merge\b"
                     r"|(?:this |the )?(?:pr|pull request) is on[- ]hold\b"
                     r"|(?:status[*_]*[ \t]*:[ \t]*[*_]*[ \t]*)?" + hold
                     + r"(?=[ \t]*(?:[:\]*_.!–—-]|$))")
        # Emphasis may surround any words. Also test the original text because
        # closing emphasis can be what ends a marker, as in "**HOLD** wait".
        if any(re.match(directive, text) for text in (marker, re.sub(r"[*_]+", "", marker))):
            return True
    return False


def has_hold(title, labels, body):
    names = {name.casefold().replace("_", "-").replace(" ", "-") for name in labels}
    title = title.casefold()
    words = title.replace("-", " ").replace("_", " ")
    # A leading "HOLD:" or "[held]" is a marker; "Hold the scroll position" is not.
    return (body_has_hold(body)
            or bool(names & {"hold", "held", "on-hold", "do-not-merge", "blocked", "merge-hold"})
            or "do not merge" in words
            or re.search(r"\bon hold\b", words) is not None
            or re.match(r"[^\w]*(?:hold|held)\s*(?:[^\w\s]|$)", title) is not None)


def contributors(commits):
    """Return the known accounts, and the commits whose contributors are unknown.

    GitHub's own committer has no account, and anyone can write Dependabot's
    address into a commit, so both count only with GitHub's valid signature.
    """
    known, unknown = [], []
    for node in commits:
        commit = node["commit"]
        signature = commit["signature"] or {}
        by_github = signature.get("isValid") is True and signature.get("wasSignedByGitHub") is True
        authors, committer = commit["authors"], commit["committer"]
        users = [author["user"] for author in authors["nodes"]]
        if not (by_github and committer["user"] is None and committer["email"] == "noreply@github.com"):
            users.append(committer["user"])
        known += [user for user in users if user]
        if (not authors["nodes"] or authors["totalCount"] != len(authors["nodes"]) or None in users
                or not by_github and any(user["login"] == DEPENDABOT for user in users)):
            unknown.append(commit["oid"])
    return known, unknown


def approval_blockers(reviews, head, involved):
    """Require a trusted approval of this exact head by someone not involved in the PR."""
    logins = {user["login"].casefold() for user in involved}
    ids = {user["id"] for user in involved}
    # If one person's decisions share a timestamp, let the least favorable one win.
    rank = {"APPROVED": 0, "DISMISSED": 1, "CHANGES_REQUESTED": 2}
    decisions = sorted((r for r in reviews if r["state"] in rank), key=lambda r: (
        r["submittedAt"], rank[r["state"]], (r["commit"] or {}).get("oid") != head))
    latest, objections, blockers = {}, {}, []
    for review in decisions:
        author, trusted = review["author"], review["authorAssociation"] in TRUSTED
        if author is None:
            if trusted:
                blockers.append("a trusted review has no identifiable author")
            continue
        latest[author["id"]] = review
        # Dismissing one review does not withdraw another one's change request.
        if trusted and review["state"] == "CHANGES_REQUESTED":
            objections[author["id"]] = author["login"]
        elif trusted and review["state"] == "APPROVED":
            objections.pop(author["id"], None)
    blockers += [f"changes requested by {login}" for login in objections.values()]
    if not any(review["state"] == "APPROVED" and review["authorAssociation"] in TRUSTED
               and (review["commit"] or {}).get("oid") == head and reviewer not in ids
               and review["author"]["login"].casefold() not in logins
               for reviewer, review in latest.items()):
        blockers.append("no independent approval of the exact head")
    return blockers


def gate(repository, pr):
    """List what blocks one selected PR, with failed checks kept apart."""
    blockers = []
    if pr["isDraft"] is not False:
        blockers.append("draft")
    if pr["hold"]:
        blockers.append("has a hold marker")
    if pr["mergeQueueEntry"] is not None or pr["autoMergeRequest"] is not None:
        blockers.append("queued, or auto-merge is enabled")
    # GitHub reports no decision when the repository does not require a review.
    if pr["reviewDecision"] not in (None, "", "APPROVED"):
        blockers.append(f"review decision is {pr['reviewDecision']}")
    known, unknown = contributors(read_all(repository, pr, COMMIT_FIELDS, lambda p: p["commits"]))
    if unknown:
        blockers.append("contributor unknown for commit "
                        + ", ".join(oid[:8] for oid in unknown)
                        + "; cannot confirm that an approval is independent")
    reviews = read_all(repository, pr, REVIEW_FIELDS, lambda p: p["reviews"])
    if pr["author"] is None:
        blockers.append("PR author unknown; cannot confirm that an approval is independent")
    else:
        known = known + [pr["author"]]
    blockers += approval_blockers(reviews, pr["headRefOid"], known)
    if pr["mergeable"] != "MERGEABLE":
        blockers.append(f"GitHub reports mergeable={pr['mergeable']}")
    pr["checks"] = read_checks(repository, pr)
    failed = [f"check {check['name']} is {check['result'] or 'UNKNOWN'}"
              for check in pr["checks"] if check["result"] not in PASSING]
    if not pr["checks"]:
        failed.append("no checks reported")
    # The overall state repeats the reasons above; report it only on its own.
    if not blockers and not failed and pr["mergeStateStatus"] != "CLEAN":
        blockers.append(f"GitHub reports merge state {pr['mergeStateStatus']}")
    prefix = f"PR #{pr['number']}: "
    return [prefix + text for text in blockers], [prefix + text for text in failed]


def policy_blockers(settings, trunk, result, policies):
    method = result["merge_method"]
    blockers = []
    if settings[{"merge": "mergeCommitAllowed", "squash": "squashMergeAllowed",
                 "rebase": "rebaseMergeAllowed"}[method]] is not True:
        blockers.append(f"The repository does not allow {method} merges")
    if settings["deleteBranchOnMerge"] is not False:
        blockers.append("The repository deletes merged branches, which other layers may still use")
    for target in dict.fromkeys(stage["configured_base"] for stage in result["stages"]):
        if "merge_queue" in policies[target]["rules"]:
            blockers.append(f"{target}: merge queue required")
        if policies[target]["merge_methods"] is None:
            blockers.append(f"{target}: cannot confirm which merge methods its protection allows")
        elif method not in policies[target]["merge_methods"]:
            blockers.append(f"{target}: its rules do not allow {method} merges")
    if len(result["before"]) > 1 and (policies[trunk]["protected"] or policies[trunk]["rules"]):
        # GitHub applies the trunk's rules to every layer only while they are stacked.
        blockers.append(f"{trunk} is protected: taking a layer out of the stack would drop "
                        "its rules from the other layers")
    branches = {entry["number"]: entry["branch"] for entry in result["before"]}
    restricted = [branches[number] for number in result["repairs"]
                  if policies[branches[number]]["protected"]
                  or {"non_fast_forward", "update"} & set(policies[branches[number]]["rules"])]
    if restricted:
        blockers.append("Rewriting is restricted on " + ", ".join(restricted))
    return blockers


# --- Plans and output -----------------------------------------------------

def build_plan(settings, stack, selected, method=None):
    """Read everything else the plan needs. method is None for verify."""
    repository, trunk = settings["nameWithOwner"], stack["trunk"]
    if trunk != settings["defaultBranchRef"]["name"]:
        raise InvalidConfiguration("The stack's trunk is not the default branch")
    prs = [read_pr(repository, layer, judge_holds=method is not None) for layer in stack["layers"]]
    validate_open_prs(repository, stack["layers"], rest_rows(
        f"repos/{repository}/pulls?state=open&per_page=100",
        ".[] | {number, base: .base.ref, head: .head.ref, head_repo: .head.repo.full_name}"))
    result = {"schema_version": 1, "operation": "stack.merge" if method else "stack.verify",
              "read_only": True, "repository": repository, "default_branch": trunk,
              "stack_number": stack["number"], "selected": selected, "merge_method": method,
              **topology(trunk, stack["layers"], selected), "pull_requests": prs,
              "policies": {}, "blockers": [], "check_failures": []}
    for below, pr in zip([None] + prs, prs):
        tip = pr["baseRef"]["target"]["oid"]
        if tip != pr["baseRefOid"]:
            if below:
                raise Refusal(f"PR #{pr['number']}: branch {pr['baseRefName']} moved; run the plan again")
            result["blockers"].append(f"PR #{pr['number']}: {trunk} has moved since the PR's base "
                                      "was recorded; update the PR branch and push")
    if method:
        for pr in prs:
            if pr["number"] in selected:
                blockers, failures = gate(repository, pr)
                result["blockers"] += blockers
                result["check_failures"] += failures
            else:
                if pr["hold"]:
                    result["blockers"].append(f"PR #{pr['number']}: held, and the merge would affect it")
                if pr["mergeQueueEntry"] is not None or pr["autoMergeRequest"] is not None:
                    result["blockers"].append(f"PR #{pr['number']}: queued, or auto-merge is enabled, "
                                              "and the merge would affect it")
        affected = [entry["branch"] for entry in result["before"] if entry["number"] in result["repairs"]]
        targets = [stage["configured_base"] for stage in result["stages"]]
        classic = {pr["baseRefName"]: pr["baseRef"]["refUpdateRule"] for pr in prs}
        result["policies"] = {branch: read_policy(repository, branch, classic.get(branch))
                              for branch in dict.fromkeys([trunk, *targets, *affected])}
        result["blockers"] += policy_blockers(settings, trunk, result, result["policies"])
    for pr in prs:
        for key in JUDGED_FIELDS:
            del pr[key]
    result["exit_code"] = 4 if result["blockers"] else 1 if result["check_failures"] else 0
    return result


def print_plan(result):
    print(f"Stack #{result['stack_number']} in {result['repository']}")
    chosen = " (selected)"
    for pr, entry in zip(result["pull_requests"], result["before"]):
        print(f"  #{entry['number']} {entry['branch']} -> {entry['base']}"
              f"{chosen if entry['number'] in result['selected'] else ''}")
        print(f"      head={pr['headRefOid']} base={pr['baseRefOid']}")
        checks = pr.get("checks")
        if checks:
            other = [f"{c['name']}: {c['result']}" for c in checks if c["result"] != "SUCCESS"]
            print(f"      {len(checks) - len(other)} of {len(checks)} checks succeeded"
                  + ("; " + ", ".join(other) if other else ""))
    if result["merge_method"]:
        print(f"Merge order ({result['merge_method']}):")
        for stage in result["stages"]:
            print(f"  #{stage['number']} into {stage['configured_base']}")
        print("Stack afterwards:" if result["after"] else "Stack afterwards: empty")
        for entry in result["after"]:
            print(f"  #{entry['number']} {entry['branch']} -> {entry['base']}")
        for entry in result["retarget"]:
            print(f"Would retarget #{entry['number']} to {entry['base']}")
        if result["repairs"]:
            print("May need their history repaired: "
                  + ", ".join(f"#{number}" for number in result["repairs"]))
    else:
        print("Checked the stack's order and commits only, not approvals, checks or holds.")
    for blocker in result["blockers"] + result["check_failures"]:
        print(f"Blocker: {blocker}")
    print("Read-only plan; nothing was changed.")


def annotate(message):
    if os.environ.get("GITHUB_ACTIONS", "").casefold() == "true":
        escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"::error::{escaped}", file=sys.stderr)


class Parser(argparse.ArgumentParser):
    def __init__(self, **options):
        super().__init__(allow_abbrev=False, **options)

    def error(self, message):
        # Report usage errors through main, so --format=json gets JSON for them too.
        raise InvalidConfiguration(f"{message}; see --help")


def parse(argv):
    parser = Parser(prog="bin/github stack", description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True, parser_class=Parser)
    merge = commands.add_parser("merge", help="plan a selective merge (requires --dry-run or --plan)")
    group = merge.add_mutually_exclusive_group(required=True)
    group.add_argument("--only", type=int, nargs="+", metavar="PR")
    group.add_argument("--through", type=int, metavar="PR")
    group.add_argument("--from", dest="start", type=int, metavar="PR")
    merge.add_argument("--to", dest="end", type=int, metavar="PR")
    merge.add_argument("--dry-run", action="store_true")
    merge.add_argument("--plan", choices=["json"])
    merge.add_argument("--merge-method", choices=["merge", "squash", "rebase"], default="squash")
    verify = commands.add_parser("verify", help="check a stack's order and commits")
    for sub in (merge, verify):
        sub.add_argument("--stack-number", type=int)
        sub.add_argument("--format", choices=["human", "json"], default="human")
        sub.add_argument("--quiet", action="store_true", help="print nothing when nothing blocks")
    args = parser.parse_args(argv)
    if args.operation == "merge" and (args.start is None) != (args.end is None):
        raise InvalidConfiguration("--from and --to must be supplied together")
    return args


def read_plan(args):
    settings = json.loads(command(
        "gh", "repo", "view", "--json", "nameWithOwner,defaultBranchRef,deleteBranchOnMerge,"
        "mergeCommitAllowed,squashMergeAllowed,rebaseMergeAllowed"))
    if args.operation == "verify":
        return build_plan(settings, discover_stack(settings["nameWithOwner"], args.stack_number), [])
    anchor = args.only[0] if args.only else args.through or args.start
    stack = discover_stack(settings["nameWithOwner"], args.stack_number, anchor)
    selected = select([layer["number"] for layer in stack["layers"]],
                      args.only, args.through, args.start, args.end)
    return build_plan(settings, stack, selected, args.merge_method)


def run(args):
    if args.operation == "merge" and not (args.dry_run or args.plan):
        raise Refusal("This command only plans; it cannot merge. Add --dry-run or --plan=json")
    try:
        command("gh", "auth", "status", "--hostname", "github.com")
    except Refusal as exc:
        raise MissingPrerequisite("The GitHub CLI (gh) must be installed and signed in") from exc
    # GitHub offers no snapshot, so read and judge everything twice. A plan holds each input
    # that matters, or the decision made from it; other changes do not refuse it.
    plan = read_plan(args)
    try:
        again = read_plan(args)
    except Refusal as exc:
        raise Refusal(f"The second read failed; run the plan again: {exc}") from exc
    if again != plan:
        changed = ", ".join(key for key in plan if plan[key] != again[key])
        raise Refusal(f"Changed while it was being read ({changed}); run the plan again")
    return plan


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    pairs = list(zip(argv, argv[1:]))
    as_json = bool({"--format=json", "--plan=json"} & set(argv)
                   or {("--format", "json"), ("--plan", "json")} & set(pairs))
    try:
        args = parse(argv)
        result = run(args)
    except Refusal as exc:
        code, message = exc.exit_code, str(exc)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        # Raw payload errors may include sensitive data.
        code, message = 4, "Unexpected response from GitHub; no plan can be shown"
    else:
        if as_json:
            print(json.dumps(result, indent=2))
        elif result["exit_code"] or not args.quiet:
            print_plan(result)
        if result["exit_code"]:
            annotate("Something blocks this stack plan; see its blockers")
        return result["exit_code"]
    print(f"stack: {message}", file=sys.stderr)
    annotate(message)
    if as_json:
        print(json.dumps({"schema_version": 1, "error": message, "exit_code": code}, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
