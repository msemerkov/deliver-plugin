"""Read a bounded data-only repository profile and bind user consent to argv."""
import json
import os
from pathlib import Path
import re
import stat

from . import ci, core, local_checks, store
from .workspace import digest, git

FILE = Path(".deliver.yaml")
LIMIT = 65536
KEYS = {"route", "base", "forge", "sensitive_paths", "required_checks", "local_checks",
        *local_checks.LEGACY}


def config_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_config_key:" + key)
        result[key] = value
    return result


def _scalar(raw):
    if re.fullmatch(r"\[[\w./*?@+, -]*\]", raw):
        return [_scalar(item.strip()) for item in raw[1:-1].split(",")] if raw[1:-1].strip() else []
    if raw.startswith(('"', '[', '{')) or raw in ("true", "false"):
        return json.loads(raw, object_pairs_hook=config_object)
    if re.fullmatch(r"'[^']+'", raw):
        return raw[1:-1]
    if not re.fullmatch(r"[\w./*?@+-]+", raw) or raw.startswith(("*", "@")):
        raise ValueError("invalid_profile")
    return raw


def _yaml(text):
    """Top-level fields, lists and check records. Inline collections use JSON."""
    result = {}
    key = None
    block = argv_block = False
    for line in text.split("\n"):
        line = line.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        if "\t" in line:
            raise ValueError("invalid_profile")
        space = len(line) - len(line.lstrip(" "))
        raw = line[space:]
        if space == 6 and argv_block and raw.startswith("- "):
            result[key][-1]["argv"].append(_scalar(raw[2:].strip()))
            continue
        argv_block = False
        # 2.7 accepted an unindented YAML sequence for sensitive_paths.
        # Keep that syntax local to this field, never to executable checks.
        if key == "sensitive_paths" and block and raw.startswith("- "):
            result[key].append(_scalar(raw[2:].strip()))
            continue
        if space == 0:
            key, sep, value = raw.partition(":")
            if not sep or key not in KEYS or key in result:
                raise ValueError("invalid_profile")
            block = not value.strip()
            result[key] = [] if block else _scalar(value.strip())
            continue
        if key is None or not block:
            raise ValueError("invalid_profile")
        items = result[key]
        if space == 2 and raw.startswith("- "):
            raw = raw[2:].strip()
            if key != "local_checks" or raw.startswith("{"):
                items.append(_scalar(raw))
                continue
            items.append({})
        elif space != 4 or key != "local_checks" or not items:
            raise ValueError("invalid_profile")
        name, sep, value = raw.partition(":")
        if not sep or name not in ("id", "argv", "required") or name in items[-1]:
            raise ValueError("invalid_profile")
        argv_block = name == "argv" and not value.strip()
        items[-1][name] = [] if argv_block else _scalar(value.strip())
    return result


def load():
    try:
        fd = os.open(FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ValueError("invalid_profile") from exc
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("invalid_profile")
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("invalid_profile")
    try:
        text = raw.decode("utf-8")
        data = (json.loads(text, object_pairs_hook=config_object)
                if text.lstrip().startswith("{") else _yaml(text))
    except (ValueError, RecursionError) as exc:
        raise ValueError("invalid_profile") from exc
    if not isinstance(data, dict) or data.keys() - KEYS:
        raise ValueError("invalid_profile")
    for key, choices in (("route", core.CLASSES), ("forge", core.FORGES)):
        if key in data and (not isinstance(data[key], str) or data[key] not in choices):
            raise ValueError("invalid_profile_" + key)
    if "base" in data and (not isinstance(data["base"], str)
                           or not re.fullmatch(r"[\w.][\w./-]*", data["base"])):
        raise ValueError("invalid_profile_base")
    paths = data.get("sensitive_paths", [])
    if not isinstance(paths, list):
        raise ValueError("invalid_profile")
    for value in paths:
        relative_path(value)
    local_checks.validate_entries(data, require_test=False)
    ci.validate_config(data)
    return data


def relative_path(value):
    if (not isinstance(value, str) or not value.strip() or "\x00" in value or value.startswith("/") or "\\" in value
            or any(part in ("", ".", "..") for part in value.split("/"))):
        raise ValueError("invalid_scope_path")
    return value


def merge_checks(config, project):
    """Replace a whole record by id in place. Append task-only checks in order."""
    defaults = local_checks.entries(project)
    if not defaults:
        return
    local_checks.validate(config, require_test=False)
    plan = {item["id"]: item for item in defaults}
    plan.update((item["id"], item) for item in local_checks.entries(config))
    for key in local_checks.LEGACY:
        config.pop(key, None)
    config["local_checks"] = list(plan.values())


def _receipt():
    common = Path(git("rev-parse", "--git-common-dir")).resolve()
    info = common.stat()
    repo = digest([str(common), info.st_dev, info.st_ino])
    path = Path.home().resolve() / ".config/deliver/profiles" / (repo + ".json")
    if path.resolve() != path or (path.exists() and not path.is_file()):
        raise ValueError("unsafe_profile_receipt")
    return path


def approval(plan):
    if not plan.get("commands_digest"):
        return "not_required"
    path = _receipt()
    try:
        record = json.loads(path.read_text())
    except (FileNotFoundError, ValueError, RecursionError):
        return "required"
    return "approved" if record == {"commands_digest": plan["commands_digest"]} else "required"


def approve(plan, confirm):
    if plan["approval"] == "required":
        path = _receipt()
        confirm(plan)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        store.atomic(path, {"commands_digest": plan["commands_digest"]})
        plan["approval"] = "approved"
    return plan
