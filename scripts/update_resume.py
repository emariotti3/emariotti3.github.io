#!/usr/bin/env python3
"""Rebuild the data behind index.html from your GitHub history.

    python3 scripts/update_resume.py            # rewrite index.html
    python3 scripts/update_resume.py --dry-run  # only print what would change

Needs the GitHub CLI logged in as you (`gh auth login`). It uses your token, so
private repositories you can read are included, but only as anonymous totals:
contribution counts and language mix. No private repository name, owner, title
or commit is ever written to the page.

What it rewrites in index.html:
  * the `const DATA = ...` line that every chart reads,
  * the summary tiles (elements with data-stat="..."),
  * the date in the footer (element with id="updated").
Everything else (the lede, strengths, selected work) is hand-written prose:
edit it in index.html directly.
"""
import argparse
import datetime as dt
import json
import re
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "index.html"
CONFIG = json.loads((Path(__file__).resolve().parent / "config.json").read_text())
LOGIN = CONFIG["login"]
IGNORED = set(CONFIG["ignored_languages"])
OVERRIDES = CONFIG.get("language_overrides", {})


# ---------------------------------------------------------------- gh helpers
def gh(*args, attempts=4):
    for attempt in range(attempts):
        out = subprocess.run(["gh", *args], capture_output=True, text=True)
        if out.returncode == 0:
            return out.stdout
        if "rate limit" in out.stderr.lower() and attempt < attempts - 1:
            wait = 60 * (attempt + 1)
            print(f"  GitHub rate limit hit, waiting {wait}s…", file=sys.stderr)
            time.sleep(wait)
            continue
        sys.exit(f"gh {' '.join(args[:3])} failed:\n{out.stderr.strip()}")


def rest(path, paginate=False):
    args = ["api", "-H", "Accept: application/vnd.github+json", path]
    if paginate:
        # --slurp gives one JSON array of pages
        args[1:1] = ["--paginate", "--slurp"]
        return [item for page in json.loads(gh(*args)) for item in page]
    return json.loads(gh(*args))


def graphql(query, **variables):
    args = ["api", "graphql", "-f", f"query={query}"]
    for k, v in variables.items():
        args += ["-F", f"{k}={v}"]
    return json.loads(gh(*args))["data"]


def search_count(q):
    return json.loads(gh("api", "-X", "GET", "search/issues", "-f", f"q={q}", "-f", "per_page=1"))["total_count"]


# ---------------------------------------------------------------- languages
def split_by_language(langs, weight):
    """Split `weight` across a repo's languages by byte size, config files left out."""
    langs = {k: v for k, v in langs.items() if k not in IGNORED and v > 0}
    total = sum(langs.values())
    if not total or not weight:
        return {}
    return {k: weight * v / total for k, v in langs.items()}


# ---------------------------------------------------------------- public: contributions calendar
YEAR_QUERY = """
query($login:String!, $from:DateTime!, $to:DateTime!) {
  user(login:$login) {
    contributionsCollection(from:$from, to:$to) {
      totalCommitContributions totalPullRequestContributions totalPullRequestReviewContributions
      totalIssueContributions totalRepositoryContributions restrictedContributionsCount
      contributionCalendar { weeks { contributionDays { date contributionCount } } }
      commitContributionsByRepository(maxRepositories:100) { contributions { totalCount } repository { ...R } }
      pullRequestContributionsByRepository(maxRepositories:100) { contributions { totalCount } repository { ...R } }
      pullRequestReviewContributionsByRepository(maxRepositories:100) { contributions { totalCount } repository { ...R } }
    }
  }
}
fragment R on Repository {
  nameWithOwner isPrivate primaryLanguage { name }
  languages(first:25, orderBy:{field:SIZE, direction:DESC}) { edges { size node { name } } }
}"""


def group_for(repo):
    if repo in CONFIG["repo_groups"]:
        return CONFIG["repo_groups"][repo]
    owner = repo.split("/")[0]
    if owner in CONFIG["owner_groups"]:
        return CONFIG["owner_groups"][owner]
    return CONFIG["own_repo_group"] if owner == LOGIN else CONFIG["default_group"]


def collect_public(years, today):
    year_rows, weeks, repos = [], [], {}
    lang_year = defaultdict(lambda: defaultdict(float))
    private_in_collection = defaultdict(int)  # private repos the calendar happened to expose by name

    for y in years:
        end = min(dt.date(y, 12, 31), today)
        c = graphql(YEAR_QUERY, login=LOGIN, **{"from": f"{y}-01-01T00:00:00Z", "to": f"{end}T23:59:59Z"})
        c = c["user"]["contributionsCollection"]
        kinds = {"commits": c["totalCommitContributions"], "prs": c["totalPullRequestContributions"],
                 "reviews": c["totalPullRequestReviewContributions"]}

        for field, kind in (("commitContributionsByRepository", "commits"),
                            ("pullRequestContributionsByRepository", "prs"),
                            ("pullRequestReviewContributionsByRepository", "reviews")):
            for entry in c[field]:
                r, n = entry["repository"], entry["contributions"]["totalCount"]
                if r["isPrivate"]:
                    # Never name it: move it to the anonymous private bucket.
                    kinds[kind] -= n
                    private_in_collection[y] += n
                    continue
                name = r["nameWithOwner"]
                rec = repos.setdefault(name, {"repo": name, "group": group_for(name), "commits": 0, "prs": 0,
                                              "reviews": 0, "value": 0,
                                              "lang": (r["primaryLanguage"] or {}).get("name") or "n/a"})
                rec[kind] += n
                rec["value"] += n
                langs = OVERRIDES.get(name) or {e["node"]["name"]: e["size"] for e in r["languages"]["edges"]}
                for lang, v in split_by_language(langs, n).items():
                    lang_year[y][lang] += v

        days = [d for w in c["contributionCalendar"]["weeks"] for d in w["contributionDays"]]
        total = sum(d["contributionCount"] for d in days)
        private = c["restrictedContributionsCount"] + private_in_collection[y]
        other = c["totalIssueContributions"] + c["totalRepositoryContributions"]
        year_rows.append({"year": y, "total": total, **kinds, "private": private, "other": other})
        weeks.append({"year": y, "weeks": weekly(days, y)})
        print(f"  {y}: {total} contributions ({private} private)", file=sys.stderr)
    return year_rows, weeks, repos, lang_year


def weekly(days, year):
    """Sum days into Sunday-starting weeks, padded to the end of the year."""
    counts = defaultdict(int)
    for d in days:
        day = dt.date.fromisoformat(d["date"])
        counts[day - dt.timedelta(days=(day.weekday() + 1) % 7)] += d["contributionCount"]
    start = dt.date(year, 1, 1)
    start -= dt.timedelta(days=(start.weekday() + 1) % 7)
    out, wk = [], start
    while wk <= dt.date(year, 12, 31):
        # the first week may start in December of the year before: label it with Jan 1
        label = max(wk, dt.date(year, 1, 1))
        out.append({"d": label.isoformat(), "n": counts.get(wk, 0)})
        wk += dt.timedelta(days=7)
    return out


# ---------------------------------------------------------------- private: anonymous totals only
def collect_private(since_year, public_names):
    """Your work per year in each private repo you can read, split by language.

    Counts your commits on every branch (each commit once) and the pull requests
    you opened. A private repo with the same name as a public one you already got
    credit for (a private copy of the same project) is skipped, so its commits are
    not counted twice. Returns only aggregates; repository names stay inside this function."""
    lang_year = defaultdict(lambda: defaultdict(float))
    since = f"{since_year}-01-01T00:00:00Z"
    private_repos = [r for r in rest("/user/repos?visibility=private&affiliation=owner,collaborator,organization_member"
                                     "&per_page=100", paginate=True)
                     if r["name"].lower() not in public_names]
    work = defaultdict(lambda: defaultdict(int))  # repo -> year -> count

    for r in private_repos:
        name = r["full_name"]
        if not r.get("size"):
            continue
        seen = set()
        for b in rest(f"/repos/{name}/branches?per_page=100", paginate=True):
            branch = b["name"].replace("/", "%2F")
            for cm in rest(f"/repos/{name}/commits?sha={branch}&author={LOGIN}&since={since}&per_page=100",
                           paginate=True):
                if cm["sha"] not in seen:
                    seen.add(cm["sha"])
                    work[name][int(cm["commit"]["author"]["date"][:4])] += 1

    # pull requests you opened in private repos (squash merges leave no commit of yours behind)
    prs = json.loads(gh("api", "-X", "GET", "search/issues", "--paginate", "--slurp",
                        "-f", f"q=author:{LOGIN} type:pr is:private", "-f", "per_page=100"))
    for page in prs:
        for pr in page["items"]:
            name = "/".join(pr["repository_url"].split("/")[-2:])
            if name.split("/")[1].lower() in public_names:
                continue
            work[name][int(pr["created_at"][:4])] += 1

    for name, per_year in work.items():
        langs = rest(f"/repos/{name}/languages")
        for y, n in per_year.items():
            for lang, v in split_by_language(langs, n).items():
                lang_year[y][lang] += v
    print(f"  private: {len(work)} repositories with your work (of {len(private_repos)} readable)", file=sys.stderr)
    return lang_year, len(work)


# ---------------------------------------------------------------- self-reported: unreadable private work
def collect_self_reported(year_rows, weeks, priv_ly):
    """Give a language to private work GitHub only counts.

    For each `self_reported` entry in config.json (a period and a language split),
    take each year's private contributions that no readable repo explains, keep the
    share that falls inside the period (by weekly activity), and split it by the
    given percentages. Returns (language totals per year, summary for the page)."""
    entries = CONFIG.get("self_reported", [])
    lang_year = defaultdict(lambda: defaultdict(float))
    summary = []
    if not entries:
        return lang_year, summary
    private = {r["year"]: r["private"] for r in year_rows}
    leftover = {y: max(0.0, private[y] - sum(priv_ly[y].values())) for y in private}
    week_rows = {w["year"]: w["weeks"] for w in weeks}
    for e in entries:
        start, end = dt.date.fromisoformat(e["from"]), dt.date.fromisoformat(e["to"])
        pct = e["languages"]
        scale = sum(pct.values())
        total = 0.0
        for y, wks in week_rows.items():
            year_total = sum(w["n"] for w in wks)
            inside = sum(w["n"] for w in wks if start <= dt.date.fromisoformat(w["d"]) <= end)
            if not year_total or not inside or not leftover[y]:
                continue
            amount = leftover[y] * inside / year_total
            leftover[y] -= amount  # a later entry cannot claim the same work
            total += amount
            for lang, share in pct.items():
                lang_year[y][lang] += amount * share / scale
        summary.append({"label": e["label"], "from": e["from"][:7], "to": e["to"][:7],
                        "languages": pct, "value": round(total)})
        print(f"  self-reported {e['label']}: {round(total)} contributions split as {pct}", file=sys.stderr)
    return lang_year, summary


# ---------------------------------------------------------------- assemble
def build():
    today = dt.date.today()
    years = list(range(CONFIG["since_year"], today.year + 1))
    print("Reading contributions…", file=sys.stderr)
    year_rows, weeks, repos, pub_ly = collect_public(years, today)
    print("Reading private repositories (totals only)…", file=sys.stderr)
    priv_ly, priv_repo_count = collect_private(CONFIG["since_year"], {n.split("/")[1].lower() for n in repos})
    self_ly, self_summary = collect_self_reported(year_rows, weeks, priv_ly)

    totals, first, last, priv_totals = defaultdict(float), {}, {}, defaultdict(float)
    for src in (pub_ly, priv_ly, self_ly):
        for y, langs in src.items():
            for lang, v in langs.items():
                totals[lang] += v
                if v >= 0.5:
                    first[lang] = min(first.get(lang, y), y)
                    last[lang] = max(last.get(lang, y), y)
    for langs in priv_ly.values():
        for lang, v in langs.items():
            priv_totals[lang] += v

    # keep languages with at least ~3 contributions of real work
    keep = [l for l in sorted(totals, key=totals.get, reverse=True) if totals[l] >= 3 and l in first]
    langs = [{"name": l, "value": round(totals[l], 1), "first": first[l], "last": last[l]} for l in keep]
    lang_year = [{"year": y, **{l: round(pub_ly[y][l] + priv_ly[y][l] + self_ly[y][l], 1) for l in keep}}
                 for y in years]

    repo_list = sorted((r for name, r in repos.items() if name not in CONFIG["hidden_repos"]),
                       key=lambda r: -r["value"])
    private_years = [r["year"] for r in year_rows if r["private"] >= 20]
    data = {
        "years": year_rows,
        "weeks": weeks,
        "langs": langs,
        "langYear": lang_year,
        "repos": repo_list,
        "privateTotal": sum(r["private"] for r in year_rows),
        "privateRepos": priv_repo_count,
        "privateYears": [min(private_years), max(private_years)] if private_years else None,
        "privateLangs": [l for l in sorted(priv_totals, key=priv_totals.get, reverse=True)
                         if priv_totals[l] >= 3][:6],
        "selfReported": self_summary,
        "selfReportedYear": {y: round(sum(v.values()), 1) for y, v in self_ly.items() if sum(v.values()) >= 0.5},
    }

    print("Counting pull requests…", file=sys.stderr)
    stats = {
        "contributions": sum(r["total"] for r in year_rows),
        "prs": search_count(f"author:{LOGIN} type:pr"),
        "merged": search_count(f"author:{LOGIN} type:pr is:merged"),
        "reviews": search_count(f"reviewed-by:{LOGIN} -author:{LOGIN} type:pr"),
        "languages": len(langs),
        "public_repos": len(repos),
        "private_repos": priv_repo_count,
        "first_year": years[0],
        "last_year": years[-1],
    }
    return data, stats, today


# ---------------------------------------------------------------- write the page
def fmt(n):
    return f"{n:,}"


def stat_tiles(s):
    return {
        "contributions": (s["contributions"], f"contributions, {s['first_year']} to {s['last_year']}"),
        "prs": (s["prs"], f"pull requests opened, {fmt(s['merged'])} merged"),
        "reviews": (s["reviews"], "pull requests reviewed for others"),
        "languages": (s["languages"], "languages with real commits"),
        "repos": (s["public_repos"] + s["private_repos"],
                  f"repositories contributed to, {s['private_repos']} of them private"),
    }


def render(html, data, stats, today):
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    html, n = re.subn(r"(const DATA = \n).*?\n", lambda m: m.group(1) + blob + "\n", html, count=1, flags=re.S)
    if n != 1:
        sys.exit("Could not find the `const DATA = ` line in index.html")
    for key, (num, label) in stat_tiles(stats).items():
        html, n = re.subn(
            rf'(<div class="stat" data-stat="{key}">).*?(</div>)',
            lambda m: f'{m.group(1)}<b data-count="{num}">{fmt(num)}</b><span>{label}</span>{m.group(2)}',
            html, count=1, flags=re.S)
        if n != 1:
            print(f"warning: no tile with data-stat=\"{key}\"", file=sys.stderr)
    date = f"{today.day} {today.strftime('%B %Y')}"
    html = re.sub(r'(<span id="updated">).*?(</span>)', lambda m: m.group(1) + date + m.group(2), html, count=1)
    return html


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="print the new numbers, do not write index.html")
    args = ap.parse_args()

    data, stats, today = build()
    print(json.dumps(stats, indent=2))
    print("languages:", ", ".join(f"{l['name']} {l['value']}" for l in data["langs"]))
    print("private work, top languages:", ", ".join(data["privateLangs"]) or "none")
    if args.dry_run:
        return
    PAGE.write_text(render(PAGE.read_text(), data, stats, today))
    print(f"Updated {PAGE.relative_to(ROOT)}. Review with `git diff`, then commit and push.")


if __name__ == "__main__":
    main()
