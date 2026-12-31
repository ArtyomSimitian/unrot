"""What the AI check (second_look.py) may see of a project: read-only, and
only files that git tracks, so it can't open an `.env` that nobody committed
(what a command prints of one is another matter: private_values). The caller
is an AI that has read a stranger's README, so every name it asks for is
untrusted: it is looked up in git's own list, never resolved from the disk.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import stat
import time
from collections.abc import Iterable, Iterator
from itertools import chain, islice
from pathlib import Path, PurePosixPath
from urllib.parse import quote, quote_plus

from unrot.checkout import git_files, top_folder

MAX_FILE = 1024 * 1024  # bytes; more is data or a bundle, not code to read
MAX_LINES = 400  # per read
MAX_CHARS = 20_000  # per answer
MAX_LINE = 400  # characters of one line; minified code has no use here
MAX_NAMES = 400
MAX_HITS = 60
SEARCH_SECONDS = 10.0

# Paths that usually hold secrets. Git may track them by mistake.
_SECRET = re.compile(
    r"(?:\.composer/|\.codex/)?auth\.json|"  # elsewhere it may well be a translation
    r"(?:.*/)?(?:"
    r"(?:\.ssh|\.aws|\.gnupg|\.kube|\.env)/.*|\.docker/config\.json"
    r"|secrets?/[^/]*\.(?:json|ya?ml|toml|ini|txt)"
    r"|\.env(?:[-_.](?!(?:py|[jt]s)$)[^/]*)?|[^/]*\.env(?:\.(?:bak|backup|old))?|\.envrc|\.dev\.vars"
    r"|\.env~|\.netrc|_netrc|\.pgpass|\.npmrc|\.pypirc|\.git-credentials|\.htpasswd|\.dockercfg|\.vault-token"
    r"|id_(?:rsa|dsa|ecdsa|ed25519)(?:_[\w-]+)?(?:\.(?:bak|old|txt))?|kubeconfig|secring\.gpg"
    r"|[^/]*credentials(?:\.(?:json|ya?ml|toml|ini|txt|csv))?"
    r"|(?:service[-_]?account|client[-_]?secret)[^/]*\.json"
    # Not a workflow such as scan-secrets.yml.
    r"|(?:(?<!\.github/workflows/)[^/]*[-_.])?secrets?(?:\.enc)?\.(?:json|ya?ml|toml|ini|txt)(?:\.bak)?"
    r"|\.s3cfg|rclone\.conf|\.config/gh/hosts\.yml|\.azure/accessTokens\.json"
    r"|\.terraformrc|\.yarnrc\.yml|\.m2/settings\.xml|wp-config\.php|local_settings\.py"
    r"|[^/]*\.(?:pem|key|p8|p12|pfx|jks|keystore|kdbx|ppk|tfvars|tfstate)(?:\.(?:json|bak|backup|old|txt))?)",
    re.IGNORECASE)
_EXAMPLE = re.compile(
    r"(?:example|sample|template)\.env|.*[._-](?:example|sample|template|dist)", re.IGNORECASE)

# Between the lines of a private key.
_BETWEEN = r"(?>(?:\\[nrt]|[\s\"',+\\])*)"
# Well-known kinds of keys, told by their form.
_KEYS = re.compile(
    # A private key: only what looks like one, so that a file that just names
    # the first line of a key isn't blanked from there on.
    r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----"
    # `(?>(?:a|b)*)`, not `(?:a|b)*+`: Python 3.11.0 to 3.11.4, as Debian 12 has it, gets that wrong.
    rf"(?>(?:{_BETWEEN}(?:[A-Za-z0-9+/=]{{20,}}+|(?:Proc-Type|DEK-Info|Version|Comment):[^\n]*+))*)"
    rf"(?:{_BETWEEN}[A-Za-z0-9+/=]{{1,19}}(?={_BETWEEN}(?:-----END|=)))?"
    # With something before each line, as `docker compose logs` and `cat -n` have it.
    r"(?:(?<=-----)[ \t]*+(?>(?:\n[^\n]{0,60}?[ |>:\t][A-Za-z0-9+/=]{40,}+[ \t]*+)+)(?:\n[^\n]{0,60}?=)?)?"
    r"|gh[pousr]_[A-Za-z0-9_]{30,}|github_pat_[A-Za-z0-9_]{30,}|glpat-[A-Za-z0-9_-]{20,}"
    r"|xox[abeprs]-[A-Za-z0-9-]{10,}|xapp-[A-Za-z0-9-]{10,}|AIza[A-Za-z0-9_-]{35}"
    r"|pypi-[A-Za-z0-9_-]{50,}|npm_[A-Za-z0-9]{36}|hf_[A-Za-z0-9]{30,}|[sr]k_(?:live|test)_[A-Za-z0-9]{20,}"
    r"|glrt-[A-Za-z0-9_-]{20,}|dckr_pat_[A-Za-z0-9_-]{20,}|whsec_[A-Za-z0-9+/=]{20,}|dop_v1_[a-f0-9]{40,}"
    r"|AGE-SECRET-KEY-1[A-Z0-9]{40,}|SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}|GOCSPX-[A-Za-z0-9_-]{20,}"
    r"|hooks\.slack\.com/services/[A-Za-z0-9/]{20,}"
    r"|discord(?:app)?\.com/api/webhooks/[0-9]+/[A-Za-z0-9_-]{40,}"
    # Groq, NVIDIA, xAI, Perplexity, LangSmith, Tavily, Shopify, Docker, GitLab
    r"|gsk_[A-Za-z0-9]{40,}|nvapi-[A-Za-z0-9_-]{40,}|xai-[A-Za-z0-9]{40,}|pplx-[A-Za-z0-9]{40,}"
    r"|lsv2_(?:pt|sk)_[a-f0-9]{32}_[a-f0-9]{10}|tvly-(?:dev-|prod-)?[A-Za-z0-9]{30,}"
    r"|shp(?:at|ca|pa|ss)_[a-fA-F0-9]{32}|dckr_oat_[A-Za-z0-9_-]{20,}"
    r"|gl(?:dt|cbt|ptt|ft|soat|agent|oas)-[A-Za-z0-9_-]{20,}"
    # Supabase, Linear, Figma, Notion, RubyGems, Sentry, Postman, Doppler, Terraform
    r"|sb_secret_[A-Za-z0-9_-]{20,}|sbp_[a-f0-9]{40}|lin_api_[A-Za-z0-9]{40}|figd_[A-Za-z0-9_-]{40,}"
    r"|ntn_[A-Za-z0-9]{40,}|rubygems_[a-f0-9]{48}|sntry[su]_[A-Za-z0-9+/=_]{40,}"
    r"|PMAK-[a-f0-9]{24}-[a-f0-9]{34}|atlasv1\.[A-Za-z0-9_=-]{60,}"
    r"|dp\.(?:pt|st|ct)\.(?:[a-z0-9_-]{1,40}\.)?[A-Za-z0-9]{40,}"
    r"|(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}+\.eyJ[A-Za-z0-9_-]{8,}+\.[A-Za-z0-9_-]{8,}"  # a JWT
    r"|(?<=://)[^\s/:@\"'<>{}$]{0,100}:[^\s/\"'<>{}$]{1,200}(?=@)"  # user:password@host
    # With a / in the password. Not http://localhost:80/a@b, http://host:port/a@b or http://[::1]:80/a@b;
    # a user name with a dot is more likely a host.
    r"|(?<=://)[^\s/:@.\[\"'<>{}$]{0,100}:(?!(?:[0-9]{1,5}|(?i:port))\b)"
    r"[^\s/@\"'<>{}$]{1,200}/(?!/)[^\s\"'<>{}$]{0,200}(?=@)"
    # A token as the only user name; without a digit it may well be a name.
    r"|(?<=://)(?=[A-Za-z_.~%-]*+[0-9])[A-Za-z0-9_.~%-]{20,}+(?=@)"
    r"|(?<![A-Za-z0-9])ya29\.[A-Za-z0-9._-]{20,}|(?<![A-Za-z0-9:/])1//0[A-Za-z0-9_-]{25,}"  # Google
    # OpenAI, Anthropic and many others; Replicate; Databricks; HashiCorp Vault
    r"|(?:(?<![A-Za-z0-9_-])|(?<=\\[nrt])|(?<=%[0-9A-F]{2}))(?:sk-[A-Za-z0-9_-]{20,}"
    r"|r8_[A-Za-z0-9]{37}|dapi[a-f0-9]{32}|hv[sb]\.(?=[A-Za-z_-]*+[0-9])[A-Za-z0-9_-]{24,})"
    r"|(?<![A-Z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Z0-9])")

# Keys that have no form of their own, told by the name in front, which stays.
_IS = r"[\"'\\]{0,2}[ \t]{0,20}(?:=>|[:=])[ \t]{0,20}[\"'\\]{0,2}"
_NAMED = re.compile(
    r"((?i:secret[ _-]?access[ _-]?key|aws[ _-]?secret[ _-]?key)(?:[ \t]?\[None\])?[^A-Za-z0-9/+\n]{1,20})"
    r"[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+])"
    rf"|((?i:account_?key){_IS})[A-Za-z0-9+/]{{40,}}+={{0,2}}"
    # Not `Authorization: Basic authentication`, which is only lower case.
    rf"|((?i:authorization(?:{_IS}|[\"'],[ \t]?[\"'])basic)(?:[ \t]{{1,20}}|%20))"
    r"(?=[A-Za-z]?[a-z]*+[A-Z0-9+/=])[A-Za-z0-9+/_-]{12,}+={0,2}(?!\()"
    r"|((?i:bearer)(?:[ \t]{1,20}|%20))(?!process\.env)(?:(?=[A-Za-z._~+/=-]*+[0-9])[A-Za-z0-9._~+/=-]{20,}+"
    r"|[A-Za-z._~+/=-]{20,}+(?![0-9(]))"
    # Of any form, but not code that gets it from elsewhere.
    rf"|((?<=:)_authToken{_IS})(?!process\.env)[^\s\"'`\\(){{}}\[\]<>$]{{8,}}+(?![(\[])")


REMOVED = "[key removed by unrot]"


def redact(text: str) -> str:
    """The text without anything that has the form of a key. Line breaks stay,
    so line numbers still fit."""
    text = _KEYS.sub(lambda m: REMOVED + "\n" * m[0].count("\n"), text)
    return _NAMED.sub(lambda m: m[m.lastindex or 0] + REMOVED, text)


def holds_secrets(name: str) -> bool:
    return bool(_SECRET.fullmatch(name)) and not _EXAMPLE.fullmatch(PurePosixPath(name).name)


# Also one in a comment: `cat .env` prints an old key there.
_SETTING = re.compile(r"\s*(?:#[#\s]*)?(?:(?:export|declare\s+-x|set\s+-a\s*;)\s+)*"
                      r"([A-Za-z_][\w.]*)\s*=\s*(.+)")
# As Node and Ruby read it too. In a comment it is prose: `# Note: ...`.
_COLON = re.compile(r"\s*(?:export\s+)?([A-Za-z_][\w.]*):\s+(.+)")
# After a name, its value as a shell reads it, if one more setting follows: `A=x B=y`, `A=x; export B=y`.
_NEXT = re.compile(r"""=((?>(?:[^\s;&"'\\]|\\.|"(?>(?:[^"\\]|\\.)*)"|'[^']*')*))"""
                   r"(?:[ \t]*(?:;|&&)[ \t]*|[ \t]+)(?=(?:export[ \t]+)?([A-Za-z_]\w*)=)")
_SECRET_NAME = re.compile(r"(?:^|[_.]|DB|PG)"
                          r"(?:PASS(?:WORD|WD|PHRASE)?|SECRET|TOKEN|(?:API|SECRET|ACCESS)?KEY)(?:[_.]|$)",
                          re.IGNORECASE)
# Set as a password in many examples, but words of ordinary output.
_COMMON = {"password", "postgres", "changeme", "changeit", "wordpress", "minioadmin", "keycloak",
           "production", "development", "localhost", "required", "optional"}
_SETTINGS_FILE = re.compile(r"\.env(?:[-_.].*)?|.*\.env(?:\.(?:bak|backup|old))?|\.envrc|\.dev\.vars",
                            re.IGNORECASE)
_BIG_FOLDERS = {".git", "node_modules", ".venv", "venv"}
MAX_FOLDERS = 200_000  # about 2 seconds, or 25 if the disk has to be asked
MAX_VALUES = 2000  # each is looked for in all output, which takes time
MAX_SETTINGS = 5 * MAX_FILE  # characters of all `.env` files


# Over more than one line, too, as a private key is.
_QUOTED = re.compile(r"""(["'])((?>(?:\\.|(?!\1)[^\\])*))\1""", re.DOTALL)
_ESCAPED = {"n": "\n", "r": "\r", "t": "\t"}
# Not a value to blank by itself: it tells redact() that what follows is a key, also another one.
_KEY_EDGE = re.compile(r"[\"']?-----[A-Z ]+-----")


def _as_quoted(value: str) -> Iterator[str]:
    """It, and as it is printed between quotes: by JSON, `export -p`, YAML, `set`, Python."""
    yield value
    yield re.sub(r'(["\\])', r"\\\1", value)
    yield re.sub(r'(["\\$`])', r"\\\1", value)
    yield value.replace("'", "''")
    yield value.replace("'", r"'\''")
    yield re.sub(r"(['\\])", r"\\\1", value)
    if "\n" not in value:
        yield json.dumps(value)[1:-1]  # also `ü` as `\u00fc`
        for form in (quote(value), quote(value, safe=""), quote_plus(value)):  # in an address
            yield form
            yield re.sub(r"%[0-9A-F]{2}", lambda m: m[0].lower(), form)


def _settings(text: str, start: int, end: int) -> Iterator[re.Match[str]]:
    """The setting on a line, and each by itself if there are more."""
    if (m := _SETTING.match(text, start, end) or _COLON.match(text, start, end)) is None:
        return
    yield m
    at, name_end = start, m.end(1)
    while more := _NEXT.match(text, name_end, end):
        if one := _SETTING.match(text, at, more.end(1)):
            yield one
        at, name_end = more.end(), more.end(2)
    if at > start and (last := _SETTING.match(text, at, end)):
        yield last


def _inside(name: str, value: str) -> Iterator[tuple[str, str]]:
    """A value with its name, and if it is JSON the strings in it: a program may print one by itself."""
    yield name, value
    if value.startswith(("{", "[")) and value.endswith(("}", "]")):
        with contextlib.suppress(ValueError, RecursionError):
            left = [(name, json.loads(value))]
            while left:
                name, part = left.pop()
                if isinstance(part, str):
                    yield name, part
                elif isinstance(part, (dict, list)):
                    left += part.items() if isinstance(part, dict) else [(name, x) for x in part]


def _forms(text: str, m: re.Match[str]) -> Iterator[str]:
    """A setting's value, in the ways that a command may print it: as it is in the file, or as a
    shell or a program reads it."""
    value = m[2].strip()
    quoted = re.match(r"""(["'])(.*?)\1""", value)
    yield quoted[2] if quoted else re.split(r"\s#", value, maxsplit=1)[0].strip()
    if not value.startswith(('"', "'")):
        # `K=x; export K`; and Node takes `x`, in such quotes, as x.
        yield re.split(r"\s#|;(?:\s|$)", value, maxsplit=1)[0].strip().strip("`")
        return
    if not quoted:
        yield value[1:]
    if whole := _QUOTED.match(text, m.start(2)):
        raw = whole[2]
        for form in (raw, re.sub(r"\\([\"'\\$`])", r"\1", raw),
                     re.sub(r"\\([\"'\\$`nrt])", lambda e: _ESCAPED.get(e[1], e[1]), raw)):
            yield form
            if "\n" in form:  # with something before each line, say
                yield from map(str.strip, form.split("\n"))


def private_values(root: Path, beside: Iterable[Path] = ()) -> list[str] | None:
    """What the `.env` files of a folder set, tracked or not, longest first.
    A local folder is copied into the container as it is, so a command can
    print them. So are the files `beside` it. None if there is too much to look for."""
    found: set[str] = set()
    left = MAX_SETTINGS
    outside = ((str(f.parent), list[str](), [f.name]) for f in beside)
    walk = os.walk(root)
    for folder, folders, names in chain(outside, islice(walk, MAX_FOLDERS)):
        folders[:] = [f for f in folders if f not in _BIG_FOLDERS]
        for name in names:
            path = os.path.join(folder, name)
            if not _SETTINGS_FILE.fullmatch(name) or _EXAMPLE.fullmatch(name) or not os.path.isfile(path):
                continue
            with contextlib.suppress(OSError), open(path, encoding="utf-8-sig", errors="replace") as f:
                text = f.read(left + 1)
                left -= len(text)
                if left < 0:
                    return None
                end = -1
                for line in text.split("\n"):
                    start, end = end + 1, end + 1 + len(line)
                    for key, value in (pair for m in _settings(text, start, end)
                                       for form in _forms(text, m) for pair in _inside(m[1], form)):
                        # A short one stands everywhere. So does a number or a plain word such as
                        # "production", unless its name says that it is a secret. `# Database =====` is a
                        # title.
                        plain = value.isalpha() or value.isdigit()
                        if len(value) >= 8 and len({*value}) > 1 and not _KEY_EDGE.fullmatch(value) and (
                                not plain or _SECRET_NAME.search(key) and value.lower() not in _COMMON):
                            found.add(value)
                            if len(found) > MAX_VALUES:
                                return None
    if next(walk, None):
        return None
    return sorted({text for value in found for text in _as_quoted(value)}, key=len, reverse=True)


class ProjectFiles:
    """list, read and search, over the files that git tracks. Each answers in
    text, also when it can't do what was asked."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        # As git holds them, so there are no links (nor submodules) among them.
        self.names = [n for n in git_files(self.root) if not holds_secrets(n)]
        self._known = frozenset(self.names)
        self.in_git = bool(self.names) or top_folder(self.root) is not None

    def list(self, folder: str = "") -> str:
        prefix = _folder(folder)
        found = [n for n in self.names if n.startswith(prefix)]
        if not found:
            return (f"No tracked files in {_short(folder)!r}." if prefix
                    else "No files: git names none here that you may open." if self.in_git
                    else "No files: this folder isn't a git repository.")
        if len(found) <= MAX_NAMES:
            return _cut("\n".join(found))
        # Too many to name: this level only, with how many files each folder holds.
        level: dict[str, int] = {}
        for name in found:
            head, slash, _ = name[len(prefix):].partition("/")
            level[prefix + head + slash] = level.get(prefix + head + slash, 0) + 1
        rows = [f"{name} ({count} files)" if name.endswith("/") else name for name, count in level.items()]
        more = [f"... and {len(rows) - MAX_NAMES} more"] if len(rows) > MAX_NAMES else []
        return _cut("\n".join(rows[:MAX_NAMES] + more))

    def read(self, name: str, first_line: int = 1) -> str:
        text = self.text(name)
        if text is None:
            return (f"Can't read {_short(name)!r}: not a text file that git tracks here, too large, "
                    "or it may hold secrets.")
        lines = text.split("\n")
        start = max(first_line, 1)
        if start > len(lines):
            return f"{name} has only {len(lines)} lines."
        out, size = [], 0
        for number, line in enumerate(lines[start - 1:start - 1 + MAX_LINES], start):
            row = f"{number}: {_short(line)}"
            size += len(row) + 1
            if size > MAX_CHARS:
                break
            out.append(row)
        end = start + len(out) - 1
        if end < len(lines):
            out.append(f"... {name} goes on; read it from line {end + 1} for more")
        return "\n".join(out)

    def search(self, wanted: str, folder: str = "") -> str:
        """Within a line. Plain text, not a pattern: one from outside could
        take forever."""
        needle = wanted.casefold()
        if not needle.strip():
            return "Nothing to search for."
        if "\n" in needle:
            return "Search for one line at a time."
        prefix, hits = _folder(folder), list[str]()
        deadline = time.monotonic() + SEARCH_SECONDS
        for name in self.names:
            if not name.startswith(prefix):
                continue
            if time.monotonic() > deadline:
                hits.append("... stopped here: too much to search; name a folder")
                break
            text = self.text(name)
            if text is None or needle not in text.casefold():
                continue
            hits += [f"{name}:{n}: {_short(line.strip())}" for n, line in enumerate(text.split("\n"), 1)
                     if needle in line.casefold()]
            if len(hits) > MAX_HITS:
                hits[MAX_HITS:] = ["... and more; search for something narrower"]
                break
        return _cut("\n".join(hits)) if hits else f"{_short(wanted)!r} is in none of the files."

    def text(self, name: str) -> str | None:
        """A file's text, without keys. None if it may not or can't be read."""
        name = name.removeprefix("./")
        if name not in self._known:
            return None
        path = self.root / name
        try:
            # Git tracks a plain file there, but on the disk it, or a folder on
            # the way to it, may have become a link that leads elsewhere.
            if path.resolve() != path:
                return None
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
                    return None
                with open(fd, "rb", closefd=False) as f:
                    data = f.read(MAX_FILE + 1)
            finally:
                os.close(fd)
        except (OSError, RuntimeError, ValueError):
            return None
        if len(data) > MAX_FILE or b"\0" in data:
            return None
        return redact(data.decode("utf-8-sig", errors="replace").replace("\r\n", "\n"))


def _folder(name: str) -> str:
    name = name.removeprefix("./").strip("/")
    return "" if name in ("", ".") else name + "/"


def _short(line: str) -> str:
    return line if len(line) <= MAX_LINE else line[:MAX_LINE] + " ... (cut)"


def _cut(text: str) -> str:
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS].rpartition("\n")[0] + "\n... (cut)"
