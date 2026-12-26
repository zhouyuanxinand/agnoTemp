"""SkillHub v1 envelope. Both repositories keep this trusted validator locally."""

import hashlib
import json
import re

ID = r"(development|runtime)/([a-z0-9]+(?:-[a-z0-9]+)*)"
LIMIT = 256 * 1024
RULE = "sorted-json-utf8-v1"
RESOURCE = re.compile(r"(references|assets)/(?!(?:credentials|secrets?)\.)[a-z0-9_-]+\.(md|txt)")
URI_AUTOLINK = re.compile(r"<[A-Za-z][A-Za-z0-9+.-]{1,31}:[^<>\x00-\x20]*>")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate key")
    return result


def parse(data):
    return json.loads(data, object_pairs_hook=unique)


def encode(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def split(sid):
    require(isinstance(sid, str), "skill id must be text")
    match = re.fullmatch(ID, sid)
    require(match and len(match[2]) <= 64, f"invalid skill id {sid}")
    return match.groups()


def description(text, name):
    """Keep the two-line header, but decode its scalar as Agno 2.5.5 does."""
    # Image receipt checks use only the stdlib helpers in this module.
    import yaml

    match = re.fullmatch(r"---\nname: ([\w-]+)\ndescription: ([^\n]+)\n---\n(.+)", text, re.DOTALL)
    require(match and match[1] == name and match[3].strip(), "check name/description/body")
    raw = match[2]
    message = "SKILL.md description: use one YAML string, quote colon-space, # and typed values"
    # Agno's directory validator splits on the first two '---' delimiters.
    require("---" not in raw and len(raw.splitlines()) == 1, message)
    try:
        tokens = list(yaml.scan(raw))
        header = yaml.safe_load(text.split("---", 2)[1]) if len(tokens) == 3 else None
    except (yaml.YAMLError, ValueError, OverflowError) as exc:
        raise ValueError(message) from exc
    require(
        len(tokens) == 3
        and isinstance(tokens[1], yaml.tokens.ScalarToken)
        and tokens[1].style in (None, "'", '"')
        and tokens[1].end_mark.index == len(raw.rstrip()),
        message,
    )
    require(isinstance(header, dict) and header.get("name") == name, "use a YAML string for name")
    value = header.get("description")
    require(
        isinstance(value, str) and value.strip() and value.isprintable() and len(value) <= 1024,
        message,
    )
    return value


def reject_uri_autolinks(text, sid, path):
    """Check CommonMark inline positions only, leaving code and escaped literals alone."""
    if "<" not in text:
        return
    from markdown_it import MarkdownIt

    def guard(state, silent):
        if URI_AUTOLINK.match(state.src, state.pos, state.posMax):
            raise ValueError(
                f"invalid link in {sid}/{path}: URI autolink is not a package resource"
            )
        return False

    # Reject before the parser normalizes URLs or suppresses particular schemes.
    parser = MarkdownIt("commonmark")
    parser.inline.ruler.before("autolink", "skillhub_uri", guard)
    parser.parse(text)


MANIFEST_FIELDS = frozenset(
    {
        "schema_version",
        "skill_id",
        "version",
        "kind",
        "owner",
        "tags",
        "requires",
        "tools",
        "data_class",
        "evals",
    }
)
VERSION = r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}"


def validate_manifest(sid, m):
    kind, _ = split(sid)
    require(
        isinstance(m, dict) and m.keys() == MANIFEST_FIELDS, "check manifest fields/dependencies"
    )
    require(
        type(m["schema_version"]) is int
        and m["schema_version"] == 1
        and m["skill_id"] == sid
        and m["kind"] == kind,
        "check id/kind/schema",
    )
    require(
        isinstance(m["version"], str)
        and re.fullmatch(VERSION, m["version"])
        and isinstance(m["owner"], str)
        and re.fullmatch("[a-z][a-z0-9-]*", m["owner"]),
        "check version/owner",
    )
    req = m["requires"]
    require(
        isinstance(req, dict)
        and set(req) == {"host", "host_contract", "tool_contract", "capabilities"}
        and all(
            isinstance(req[k], str) and req[k].strip() and req[k].isprintable()
            for k in ("host", "host_contract", "tool_contract")
        ),
        "check host contract/dependencies",
    )
    for values in (m["tags"], m["tools"], req["capabilities"]):
        require(
            isinstance(values, list)
            and all(isinstance(v, str) and re.fullmatch("[a-z][a-z0-9_-]*", v) for v in values)
            and len(set(values)) == len(values),
            "check tags/tools/capabilities",
        )
    require(
        req["capabilities"] and m["data_class"] == "synthetic" and m["evals"] == "evals/cases.json",
        "check capabilities/data/evals",
    )


def validate(sid, files):
    """Archive is the canonical path -> exact UTF-8 text map. All modes fixed 100644."""
    kind, name = split(sid)
    require(len(files) <= 32 and len(encode(files)) <= LIMIT, "package limit")
    permitted = {"SKILL.md", "manifest.yaml", "evals/cases.json"}
    if kind == "development":
        permitted.add("agents/openai.yaml")
    for path, content in files.items():
        resource = RESOURCE.fullmatch(path)
        require(path in permitted or resource, f"invalid path {path}")
        require(not resource or kind == "development", f"runtime cannot deliver {path}")
        require(
            "\0" not in content and not content.startswith("#!") and "\r" not in content,
            "require LF text only",
        )
        if path == "agents/openai.yaml":
            require(
                re.fullmatch(
                    r'interface:\n  display_name: "[^"\n]+"\n  short_description: "[^"\n]+"\n'
                    r'  default_prompt: "[^"\n]+"\n?',
                    content,
                )
                and f"${name}" in content,
                "use interface strings only, no assistant dependencies",
            )
        if path.endswith(".md"):
            reject_uri_autolinks(content, sid, path)
            for target in re.findall(r"\]\(([^)]*)\)", content):
                require(
                    kind == "development"
                    and path == "SKILL.md"
                    and RESOURCE.fullmatch(target)
                    and target in files,
                    f"invalid link {target} in {sid}: only development SKILL.md can link packaged text",
                )
            require(
                not re.search(r"(?im)^\s*\[[^\]]+\]:|<\s*(?:a|img|script)\b", content),
                "use relative inline links",
            )
    summary = description(files["SKILL.md"], name)
    m = parse(files["manifest.yaml"])
    validate_manifest(sid, m)
    cases = parse(files[m["evals"]])
    require(
        isinstance(cases, list) and {c["select"] for c in cases} == {True, False},
        "need positive and negative cases",
    )
    require(
        all(
            type(c["select"]) is bool
            and all(isinstance(c[k], str) and c[k].strip() for k in ("input", "expect"))
            for c in cases
        ),
        "check eval fields",
    )
    return {
        **m,
        "description": summary,
        "example": next(c["input"] for c in cases if c["select"]),
        "artifact_sha256": digest(encode(files)),
    }


def catalog(packages):
    rows = []
    names = set()
    for sid, files in sorted(packages.items()):
        try:
            name = split(sid)[1]
            require(name not in names, "duplicate name")
            names.add(name)
            rows.append(validate(sid, files))
        except (ValueError, KeyError, TypeError, IndexError) as e:
            raise ValueError(f"{sid} package: {e}. Check manifest, paths and evals") from e
    require(rows, "empty catalog")
    return rows


def immutable(old, new):
    prior = {(r["skill_id"], r["version"]): r["artifact_sha256"] for r in old}
    for row in new:
        key = row["skill_id"], row["version"]
        require(
            prior.get(key, row["artifact_sha256"]) == row["artifact_sha256"],
            f"{key} changed contents: bump version",
        )
