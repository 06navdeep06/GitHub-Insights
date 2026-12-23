# GitHub Insights

Audits every public repository on a GitHub account and tells you what is wrong with it: leaked
credentials, databases left in old commits, files that do not parse, dead website links,
instructions that point at files that do not exist.

It needs Python 3.9 or newer and git. There is nothing else to install, and public repositories
need no token.

## Run it

```bash
pip install git+https://github.com/06navdeep06/GitHub-Insights
```

```bash
gh-insights octocat               # every repository of a user or organisation
gh-insights octocat/Hello-World   # one repository
gh-insights .                     # the repository in this folder, before you push it
```

From a clone, without installing: `python main.py octocat`.

The report lists each problem with the evidence and what to do about it:

```
octocat/example  (5 stars)
---------------
  HIGH    1 credential in the source  [secret]
            config.py:12  GitHub token
          > Revoke each one where it was issued, then read it from the environment. ...
  MEDIUM  The website link answers 404  [dead-homepage]
            https://example.com/old
          > Redeploy it, or remove the link from the repository's About box.
```

The value of a credential is never printed, only where it is, so a report is safe to paste.

## What it checks

| Severity | Check | Reports |
|---|---|---|
| high | `secret` | AWS, GitHub, Slack, Google, Stripe, OpenAI, Anthropic and Discord keys, private keys, and random-looking strings assigned to names like `api_key` |
| high | `sensitive-file` | `.env` files, databases, key files that are committed now |
| high | `sensitive-history` | the same, deleted since but still in an old commit |
| high | `syntax-error` | Python files and `package.json` that cannot be parsed |
| medium | `no-readme`, `thin-readme` | a README that is missing or under 40 words |
| medium | `readme-mismatch` | links, scripts and test folders in the README that do not exist |
| medium | `dead-homepage` | a website link that answers 404 or 410 |
| medium | `generated-files` | `venv`, `node_modules`, `__pycache__` and similar |
| medium | `no-license`, `empty-license` | a licence that is missing or blank |
| medium | `placeholder` | "Your Name" and `yourusername` left in package details |
| low | `no-tests`, `no-ci`, `about-box` | tests, a workflow that runs them, a description and topics |

## Options

| Option | |
|---|---|
| `--format text\|markdown\|json` | Markdown gives a checklist you can paste into an issue |
| `-o FILE` | write the report to a file |
| `--forks` | include forks |
| `--fail-on high\|medium\|low` | exit with 1 if anything that serious is found |

GitHub allows 60 requests an hour without a token. One account usually takes one or two. If you
reach the limit, set `GITHUB_TOKEN`; a token with no scopes is enough.

### In a workflow

```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0   # so the history can be checked too
- run: pip install git+https://github.com/06navdeep06/GitHub-Insights
- run: gh-insights . --fail-on high
```

## Limits

- The secret check reads current files, not old versions of them. For a full history scan use a
  dedicated tool such as gitleaks.
- A random-looking string is reported as a *possible* key. Look before you revoke.
- Private repositories can be audited from a local clone, not by account name.

## Tests

```bash
python -m unittest discover -s tests
```
