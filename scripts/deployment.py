"""Generate a public build receipt and verify the deployed site (read-only)."""

import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha1
from http.client import HTTPException
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tomllib
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ORG = "https://api.github.com/repos/spot64-chess"
SITE = "https://spot64-chess.github.io/website/docs/deployment.json"
WORKFLOW = f"{ORG}/website/actions/workflows/pages.yml/runs"
EVENTS = ("schedule", "push", "workflow_dispatch")
DAY = timedelta(days=1)
RECEIPT = "deployment.json"


def is_commit(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def blob_sha(raw):
    """Git blob identity of the actual bytes consumed by the renderer."""
    digest = sha1(f"blob {len(raw)}\0".encode())
    digest.update(raw)
    return digest.hexdigest()


def source_path(path):
    return (isinstance(path, str) and bool(path) and
            not PurePosixPath(path).is_absolute() and ".." not in PurePosixPath(path).parts
            and str(PurePosixPath(path)) == path)


def product_inputs(lookup, website_sha, entry):
    inputs = entry["inputs"]
    if not isinstance(inputs, dict) or set(inputs) != {"pages", "media", "links"}:
        raise ValueError("incomplete input inventory")
    pages, media, links = (inputs[key] for key in ("pages", "media", "links"))
    for inventory in (pages, media, links):
        if not isinstance(inventory, dict) or not all(source_path(path) for path in inventory):
            raise ValueError("invalid input paths")
    if not pages or not all(is_commit(digest) for digest in (*pages.values(), *media.values())):
        raise ValueError("invalid file identities")
    if not all(kind in ("exists", "directory") for kind in links.values()):
        raise ValueError("invalid link dependency")
    manifest = tomllib.loads(lookup(
        f"https://raw.githubusercontent.com/spot64-chess/website/{website_sha}/scripts/docs.toml",
        as_json=False))
    if set(pages) != {page["source"] for section in manifest["section"] for page in section["pages"]}:
        raise ValueError("receipt does not cover the deployed manifest")
    return inputs


def product_tree(lookup, commit):
    data = lookup(f"{ORG}/spot64/git/trees/{commit}?recursive=1")
    if data["truncated"] is not False or not isinstance(data["tree"], list):
        raise ValueError("incomplete Git tree")
    entries = {}
    for item in data["tree"]:
        if (item["type"], item["mode"]) not in {
            ("blob", "100644"), ("blob", "100755"), ("blob", "120000"),
            ("tree", "040000"), ("commit", "160000"),
        }:
            raise ValueError("invalid Git tree entry")
        path = item["path"]
        if not source_path(path) or path in entries or not is_commit(item["sha"]):
            raise ValueError("invalid Git tree")
        entries[path] = item
    return entries


def changed_inputs(inputs, tree):
    changed = []
    for group in ("pages", "media"):
        for path, digest in inputs[group].items():
            item = tree.get(path, {})
            if (item.get("type") != "blob" or item.get("mode") not in ("100644", "100755")
                    or item.get("sha") != digest):
                changed.append(path)
    for path, kind in inputs["links"].items():
        if path == ".":
            continue
        item = tree.get(path, {})
        if kind == "directory":
            matches = item.get("type") == "tree"
        else:
            matches = item.get("type") == "tree" or item.get("mode") in ("100644", "100755")
        if not matches:
            changed.append(path)
    return sorted(set(changed))


def revision(root):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()

    try:
        if Path(git("rev-parse", "--show-toplevel")).resolve() != root.resolve():
            return {"commit": None, "clean": False}
        return {
            "commit": git("rev-parse", "HEAD"),
            "clean": not git("status", "--porcelain", "--untracked-files=all"),
        }
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "clean": False}


def write_receipt(out, website, product):
    path = out / RECEIPT
    path.write_text(json.dumps({"website": website, "product": product}, indent=2) + "\n", encoding="utf-8")
    return path


def fetch(url, *, as_json=True):
    request = Request(url, headers={"User-Agent": "spot64-deployment-check", "Cache-Control": "no-cache"})
    with urlopen(request, timeout=8) as response:
        text = response.read().decode("utf-8")
    return json.loads(text) if as_json else text


def due_schedule(workflow, now):
    # Read the actual deployed policy rather than maintaining a second cron.
    # Only the workflow's present single, daily UTC cron shape is supported.
    crons = re.findall(r"^\s*-\s*cron:\s*['\"]([^'\"]+)['\"]\s*$", workflow, re.M)
    if len(crons) != 1:
        raise ValueError("expected a single daily Pages schedule")
    match = re.fullmatch(r"(\d{1,2}) (\d{1,2}) \* \* \*", crons[0])
    if not match:
        raise ValueError("unsupported Pages schedule")
    minute, hour = map(int, match.groups())
    due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return due if now >= due else due - DAY


def parse_run(data, event):
    runs = data["workflow_runs"]
    if not isinstance(runs, list):
        raise ValueError("malformed workflow runs")
    if not runs:
        return None
    run = runs[0]
    created = datetime.fromisoformat(run["created_at"])
    status, conclusion = run["status"], run["conclusion"]
    if (created.tzinfo is None or run["event"] != event or run["head_branch"] != "main"
            or status not in {"completed", "queued", "in_progress", "requested", "waiting", "pending"}
            or (status == "completed" and not isinstance(conclusion, str))):
        raise ValueError("malformed workflow run")
    return created, status, conclusion


def check(lookup=fetch, now=None):
    """Return independent findings; unavailable evidence never implies freshness."""
    now = now or datetime.now(timezone.utc)
    findings = []

    def report(state, text):
        findings.append((state, text))

    def read(label, operation):
        try:
            return operation()
        except HTTPError as exc:
            report("UNAVAILABLE", f"{label}: HTTP {exc.code}" + (
                " (receipt not yet published or missing)" if label == "receipt" and exc.code == 404 else ""))
        except (URLError, HTTPException, OSError, ValueError, TypeError, KeyError, IndexError):
            report("UNAVAILABLE", f"{label}: missing, malformed or inaccessible metadata")
        return None

    def receipt():
        data = lookup(SITE)
        if not isinstance(data, dict):
            raise ValueError("invalid receipt")
        return data

    deployed = read("receipt", receipt)
    expected = {}
    for source, repo in (("website", "website"), ("product", "spot64")):
        def head():
            sha = lookup(f"{ORG}/{repo}/commits/main")["sha"]
            if not is_commit(sha):
                raise ValueError("invalid commit")
            return sha

        expected[source] = read(f"{source} main", head)
        if deployed is None:
            if expected[source] is not None:
                report("EXPECTED", f"{source} main: {expected[source]}")
            continue
        entry = deployed.get(source)
        if not isinstance(entry, dict) or not is_commit(entry.get("commit")) or entry.get("clean") is not True:
            report("UNAVAILABLE", f"{source}: receipt does not identify a clean committed source")
            if expected[source] is not None:
                report("EXPECTED", f"{source} main: {expected[source]}")
        elif expected[source] is not None:
            sha = entry["commit"]
            if source == "website":
                state = "MATCH" if sha == expected[source] else "STALE"
                report(state, f"{source}: deployed {sha}; expected {expected[source]}")
            else:
                website = deployed.get("website")
                if (not isinstance(website, dict) or not is_commit(website.get("commit"))
                        or website.get("clean") is not True):
                    report("UNAVAILABLE", "product: cannot identify the deployed documentation manifest")
                    continue
                def compare_product():
                    inputs = product_inputs(lookup, website["commit"], entry)
                    original = product_tree(lookup, sha)
                    if changed_inputs(inputs, original):
                        raise ValueError("receipt inputs do not match the deployed commit")
                    if sha == expected[source]:
                        return []
                    return changed_inputs(inputs, product_tree(lookup, expected[source]))

                changed = read("product documentation inputs", compare_product)
                if changed is not None:
                    state = "STALE" if changed else "MATCH"
                    detail = f"; changed inputs: {', '.join(changed)}" if changed else "; documentation inputs unchanged"
                    report(state, f"product: deployed {sha}; expected {expected[source]}{detail}")
        else:
            report("DEPLOYED", f"{source}: {entry['commit']}")

    due = None
    if expected["website"] is not None:
        due = read("Pages schedule", lambda: due_schedule(lookup(
            f"https://raw.githubusercontent.com/spot64-chess/website/{expected['website']}/.github/workflows/pages.yml",
            as_json=False), now))

    runs = {}
    for event in EVENTS:
        # Wrap an empty, successfully queried history separately from an error.
        result = read(f"{event} history", lambda: (parse_run(lookup(
            f"{WORKFLOW}?branch=main&event={event}&per_page=1"), event),))
        if result is not None:
            runs[event] = result[0]

    if due is not None and "schedule" in runs:
        scheduled = runs["schedule"]
        if scheduled is None or scheduled[0] < due - DAY:
            report("MISSED", f"no scheduled Pages run recorded since {(due - DAY).isoformat()} (full daily period)")
        elif scheduled[0] < due:
            report("PENDING", f"no scheduled Pages run for {due.isoformat()} yet; waiting until {(due + DAY).isoformat()}")
        else:
            report("MATCH", f"scheduled Pages run recorded at {scheduled[0].isoformat()}")

    def run_result(label, run):
        created, status, conclusion = run
        if status != "completed":
            report("PENDING", f"{label} {created.isoformat()}: {status}")
        elif conclusion != "success":
            report("FAILED", f"{label} {created.isoformat()}: {conclusion}")
        else:
            report("MATCH", f"{label} {created.isoformat()}: success")

    if runs.get("schedule") is not None:
        run_result("latest scheduled Pages run", runs["schedule"])
    candidates = [run for run in runs.values() if run is not None]
    if len(runs) == len(EVENTS) and candidates:
        run_result("latest publishing Pages run", max(candidates, key=lambda run: run[0]))
    return findings


def exit_code(findings):
    states = {state for state, _ in findings}
    if states & {"STALE", "MISSED", "FAILED"}:
        return 1
    if states & {"UNAVAILABLE", "PENDING"}:
        return 2
    return 0


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    findings = check()
    for state, message in findings:
        print(f"{state}: {message}")
    result = exit_code(findings)
    print(("CURRENT", "NOT CURRENT", "NOT VERIFIED")[result])
    return result


if __name__ == "__main__":
    raise SystemExit(main())
