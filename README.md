# emariotti3.github.io

My résumé page: a single `index.html` with charts drawn from my GitHub history.

## Updating the numbers

Requirements: Python 3.9+ and the [GitHub CLI](https://cli.github.com/) logged in as me (`gh auth login`).

```bash
python3 scripts/update_resume.py --dry-run   # print the new numbers only
python3 scripts/update_resume.py             # rewrite index.html
git diff                                     # check what changed
git commit -am "Update résumé data" && git push
```

A run takes one to three minutes. If GitHub rate-limits it, the script waits and retries.

What the script rewrites: the `const DATA = …` line the charts read, the summary tiles (`data-stat="…"`) and the date in the footer. The prose (intro, strengths, selected work) is hand-written: edit it in `index.html`.

## Private repositories

Private repositories I can read count toward the totals and the language mix only: commits on every branch and pull requests I opened. Their names, owners, titles and commits are never written to the page. Private work in repositories I can no longer read appears only as GitHub's anonymous yearly count.

## Settings: `scripts/config.json`

- `owner_groups`, `repo_groups`: which bubble group a public repository belongs to. Any other repository of mine goes to "Personal projects".
- `hidden_repos`: public repositories counted in the totals but not drawn as a bubble.
- `ignored_languages`: build and config languages left out of the language shares.
- `language_overrides`: languages to use instead of what GitHub reports for a repository.
