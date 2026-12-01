#!/usr/bin/env python3
"""Check that no secret and nothing org- or project-specific is about to be committed.

Everything here must work for any project in any organization, and no secret
may ever reach the remote. This script checks the files git would commit:
tracked files plus untracked ones that are not gitignored. Gitignored files
(.env, real project presets, the private-terms list) are never read.

    python scripts/check_portability.py                 # check the tree
    python scripts/check_portability.py --message FILE  # check a commit message

Checks:
  1. Every plugin with a project-presets/ folder has a .gitignore that keeps
     everything in it local except sample/.
  2. No file under project-presets/ other than sample/ is tracked or staged.
  3. No secret: token shapes (GitHub, AWS, Slack, OpenAI/Anthropic, Google,
     Twilio, JWT), private-key blocks, credentials inside URLs, password/token/
     api-key assignments with a real-looking value, and no .env or key file.
  4. No file contains a ticket key, a private wiki/tracker link, a real email
     address, or a term listed in the private-terms list.
  5. The author and committer emails have no private term (an employer email
     set globally would otherwise be published with every personal commit).

The private-terms list holds names too private to commit: the employer, its
repos, its internal apps. Writing them into this script would publish them, so
they live in .skill-lint-private-terms at the repo root (gitignored), one
case-insensitive regex per line, `#` comments allowed. The env var
SKILL_LINT_PRIVATE_TERMS adds more, os.pathsep-separated.

A false positive can be silenced by putting `commit-check: allow` on the same
line. Never use it for a real secret: move the value into the gitignored .env.

Exit code 1 means something must be fixed before committing.
Python 3, standard library only.
"""

import os
import re
import subprocess
import sys

PRIVATE_TERMS_FILE = ".skill-lint-private-terms"
PRIVATE_TERMS_ENV = "SKILL_LINT_PRIVATE_TERMS"
ALLOW_MARKER = "commit-check: allow"

# Shapes that give themselves away on any team.
SHAPES = {
    "ticket key": re.compile(
        # standards that share the shape, then placeholders (PROJ-1234, ACME-101)
        r"\b(?!(?:JSR|SHA|RFC|ISO|IEC|UTF|AES|RSA|TLS|SSL|CVE|JEP|JDK|HTTP|MD|SQL|"
        r"CP|WIN|GMT|UTC|HHH|CC|PROJ|ACME|ABC|KEY|XXX)-)"
        r"[A-Z]{2,5}-\d{3,6}\b"),
    "private wiki/tracker link": re.compile(
        # placeholder sites (acme, example, your-org) are fine in samples
        r"\b(?:confluence|jira|wiki)\.[\w.-]+/|"
        r"\b(?!(?:acme|example|your-[\w-]+)\.atlassian\.net)[\w.-]+\.atlassian\.net\b"),
    # the domain must end in a word (not `pkg@1.2.3`); `git@host` is an ssh user
    "email address": re.compile(r"\b(?!git@)[\w.+-]+@((?:[\w-]+\.)+[A-Za-z]{2,})\b"),
}

# Email domains that name nobody.
SAFE_EMAIL_DOMAINS = re.compile(
    r"(?:^|\.)(?:example\.(?:com|org|net)|acme\.\w+|users\.noreply\.github\.com|"
    r"github\.com|anthropic\.com)$", re.IGNORECASE)

# Secrets whose shape alone proves what they are.
SECRET_SHAPES = {
    "private key": re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    "AWS access key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "GitHub token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})\b"),
    "Slack token": re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    "OpenAI/Anthropic key": re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    "Twilio SID/key": re.compile(r"\b(?:AC|SK)[0-9a-f]{32}\b"),
    "JWT": re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
}

# `password = "..."`, `apiKey: ...`, `"client_secret": "..."` and the like.
SECRET_ASSIGNMENT = re.compile(
    r"([\w.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|"
    r"private[_-]?key|credentials?)[\w.-]*)[\"']?\s*(?::=|=|:)\s*[\"']?([^\s\"'`,;#)]+)",
    re.IGNORECASE)
# `scheme://user:password@host`
URL_CREDENTIALS = re.compile(r"\b[a-z][a-z0-9+.-]*://([^\s/:@'\"]+):([^\s/@'\"]+)@", re.IGNORECASE)

# Values that are clearly not a real secret.
PLACEHOLDER = re.compile(
    r"your|example|changeme|change[_-]?me|placeholder|dummy|sample|redacted|xxx|\*\*\*|"
    r"<|>|\$|\{|\}|%|\(|\[|process\.env|getenv|environ|\.\.\.", re.IGNORECASE)

SECRET_FILE_NAMES = {"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "credentials.json",
                     ".netrc", ".pgpass"}
SECRET_FILE_EXT = {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".ppk"}
SAFE_ENV_SUFFIXES = {"example", "sample", "template", "dist", "defaults"}

BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".zip", ".pyc", ".jar",
              ".class", ".woff", ".woff2", ".ttf", ".eot", ".exe", ".dll", ".so",
              ".xlsx", ".xls", ".docx", ".pptx", ".gz", ".tar", ".7z", ".mp4", ".mp3"}
MAX_BYTES = 5 * 1024 * 1024
SELF = os.path.normpath("scripts/check_portability.py")


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True,
                          check=True, encoding="utf-8").stdout


def committable_files():
    """Tracked files plus untracked files that are not gitignored."""
    out = git("ls-files", "--cached", "--others", "--exclude-standard", "-z")
    return sorted({p for p in out.split("\0") if p and os.path.isfile(p)})


def private_terms(root):
    raw = os.environ.get(PRIVATE_TERMS_ENV, "").split(os.pathsep)
    path = os.path.join(root, PRIVATE_TERMS_FILE)
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            raw += f.read().splitlines()
    terms = []
    for term in (t.strip() for t in raw):
        if not term or term.startswith("#"):
            continue
        try:
            terms.append(re.compile(term, re.IGNORECASE))
        except re.error as exc:
            print(f"{PRIVATE_TERMS_FILE}: skipping bad regex {term!r}: {exc}",
                  file=sys.stderr)
    return terms


def check_preset_gitignores(root):
    problems = []
    plugins = os.path.join(root, "plugins")
    if not os.path.isdir(plugins):
        return problems
    for name in sorted(os.listdir(plugins)):
        if not os.path.isdir(os.path.join(plugins, name, "project-presets")):
            continue
        gi = os.path.join(plugins, name, ".gitignore")
        lines = set()
        if os.path.isfile(gi):
            with open(gi, encoding="utf-8") as f:
                lines = {l.strip() for l in f}
        for needed in ("project-presets/*", "!project-presets/sample/"):
            if needed not in lines:
                problems.append(f"plugins/{name}/.gitignore: missing line `{needed}`")
    return problems


def check_preset_files(files):
    problems = []
    for p in files:
        parts = p.replace("\\", "/").split("/")
        if "project-presets" in parts:
            i = parts.index("project-presets")
            if i + 1 < len(parts) and parts[i + 1] != "sample":
                problems.append(f"{p}: real project preset would be committed "
                                "(only project-presets/sample/ may be)")
    return problems


def check_secret_files(files):
    problems = []
    for p in files:
        name = os.path.basename(p).lower()
        if name == ".env" or (name.startswith(".env.")
                              and name.split(".", 2)[2] not in SAFE_ENV_SUFFIXES):
            problems.append(f"{p}: env file would be committed (gitignore it; "
                            "commit a .env.example with placeholders instead)")
        elif name in SECRET_FILE_NAMES or os.path.splitext(name)[1] in SECRET_FILE_EXT:
            problems.append(f"{p}: key or credentials file would be committed")
    return problems


def looks_real(value):
    """True when an assigned value looks like an actual secret, not a placeholder."""
    if len(value) < 8 or PLACEHOLDER.search(value) or len(set(value)) < 4:
        return False
    if value.lower() in {"true", "false", "null", "none", "required", "optional"}:
        return False
    # a reference such as config.password or this.apiKey, not a literal
    if re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+", value):
        return False
    has_digit = any(c.isdigit() for c in value)
    mixed = any(c.islower() for c in value) and any(c.isupper() for c in value)
    return has_digit or (mixed and len(value) >= 12)


def line_problems(line, terms):
    """Every problem on one line, as (label, matched text). Secrets are shown cut short."""
    if ALLOW_MARKER in line:
        return []
    found = []
    for label, rx in SECRET_SHAPES.items():
        for m in rx.finditer(line):
            found.append((f"secret ({label})", m.group(0)[:8] + "..."))
    for m in SECRET_ASSIGNMENT.finditer(line):
        if looks_real(m.group(2)):
            found.append(("secret (assigned value)", f"{m.group(1)}=..."))
    cred_spans = []
    for m in URL_CREDENTIALS.finditer(line):
        cred_spans.append(m.span())
        if not PLACEHOLDER.search(m.group(2)) and m.group(2).lower() not in {"password", "pass"}:
            found.append(("secret (credentials in URL)", f"{m.group(1)}:...@"))
    for label, rx in SHAPES.items():
        for m in rx.finditer(line):
            if label == "email address" and (
                    SAFE_EMAIL_DOMAINS.search(m.group(1))
                    or any(s <= m.start() < e for s, e in cred_spans)):
                continue
            found.append((label, m.group(0)))
    for rx in terms:
        m = rx.search(line)
        if m:
            found.append(("private term", m.group(0)))
    return found


def read_text(path):
    if os.path.splitext(path)[1].lower() in BINARY_EXT:
        return None
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return None
        with open(path, "rb") as f:
            data = f.read()
        if b"\0" in data[:8192]:
            return None
        return data.decode("utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def check_contents(files, terms):
    problems = []
    for p in files:
        if os.path.normpath(p) == SELF:
            continue
        text = read_text(p)
        if text is None:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for label, hit in line_problems(line, terms):
                problems.append(f"{p}:{n}: {label}: {hit}")
    return problems


def check_identity(terms):
    """The author and committer emails are published with the commit too."""
    problems = []
    for var in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        try:
            ident = git("var", var).strip()
        except subprocess.CalledProcessError:
            continue
        email = ident[ident.find("<") + 1:ident.find(">")] if "<" in ident else ""
        hits = [rx.search(email).group(0) for rx in terms if rx.search(email)]
        if hits:
            problems.append(f"{var.split('_')[1].lower()} email {email} has private term "
                            f"{hits[0]!r}; set `git config user.email` to your "
                            "users.noreply.github.com address")
    return problems


def report(problems, what):
    if problems:
        print(f"A secret or org-/project-specific content would be committed ({what}):")
        for p in problems:
            print(f"  {p}")
        print("Move it into the gitignored .env, replace it with a made-up "
              "name (acme), or drop it.")
        return 1
    return 0


def check_message(path, terms):
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    problems = [f"commit message:{n}: {label}: {hit}"
                for n, line in enumerate(lines, 1) if not line.startswith("#")
                for label, hit in line_problems(line, terms)]
    return report(problems, "commit message")


def main(argv):
    root = git("rev-parse", "--show-toplevel").strip()
    if len(argv) == 2 and argv[0] == "--message":
        msg = os.path.abspath(argv[1])
        return check_message(msg, private_terms(root))
    os.chdir(root)
    files = committable_files()
    terms = private_terms(root)
    problems = (check_identity(terms)
                + check_preset_gitignores(root) + check_preset_files(files)
                + check_secret_files(files) + check_contents(files, terms))
    if not terms:
        print(f"note: no {PRIVATE_TERMS_FILE} found; only secrets and generic shapes "
              "were checked. Add your employer's name and repo prefixes there.",
              file=sys.stderr)
    if report(problems, "files"):
        return 1
    print(f"OK: {len(files)} files checked, no secret and nothing org- or "
          "project-specific found.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
