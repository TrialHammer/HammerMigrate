"""Format-specific physical storage migration; snapshots move by owner index."""

import csv, io, json, os, re
import tomllib
from pathlib import Path
import yaml
from yaml_storage import parse as parse_yaml
from common import patch, safe_path, sha, ignored_path, parse_json
import nbt
from discovery import HISTORY, plan_response_cache

PLAYER_FILES = {"usercache.json", "ops.json", "whitelist.json", "banned-players.json"}


def contains_identity(raw, ident, target=False):
    name = ident.new if target else ident.old
    uid = ident.new_uuid if target else ident.old_uuid
    binary = ident.raw_new if target else ident.raw_old
    lowered = raw.lower()
    return (
        binary in raw or uid.encode() in lowered or uid.replace("-", "").encode() in lowered
        or re.search(rb"(?<![A-Za-z0-9_])" + re.escape(name.encode()) + rb"(?![A-Za-z0-9_])", raw, re.I)
    )


def render_yaml(value):
    text = yaml.safe_dump(value, sort_keys=False, allow_unicode=True)
    if parse_yaml(text) != value:
        raise ValueError("Structured YAML merge roundtrip failed")
    return text.encode()


def shopkeepers_log(raw, ident, location):
    # Shopkeepers' item metadata can contain unescaped CSV quotes and commas.
    # Its leading identity fields are stable; leave the metadata tail verbatim.
    lines = raw.decode("utf8").splitlines(keepends=True)
    header = next((i for i, line in enumerate(lines) if line.strip() not in ("", ",")), None)
    prefix = ["time", "player_uuid", "player_name", "shop_uuid", "shop_type",
              "shop_world", "shop_x", "shop_y", "shop_z", "shop_owner_uuid", "shop_owner_name"]
    if header is None or next(csv.reader([lines[header]]))[:len(prefix)] != prefix:
        raise ValueError("Unsupported Shopkeepers trade log header")
    field = re.compile(r'(?:"(?:[^"]|"")*"|[^",\r\n]*),')
    for index in range(header + 1, len(lines)):
        line = lines[index]
        pos = 0
        edits = []
        for key in prefix:
            match = field.match(line, pos)
            if not match:
                if contains_identity(line.encode(), ident):
                    raise ValueError("Malformed Shopkeepers trade identity prefix")
                edits.clear()
                break
            token = match.group()[:-1]
            if key in ("player_uuid", "player_name", "shop_owner_uuid", "shop_owner_name"):
                value = next(csv.reader([token]))[0] if token else ""
                result = ident.scalar(value, "uuid" if key.endswith("_uuid") else "name", location + "." + key)
                if result != value:
                    edits.append((pos, match.end() - 1, '"' + result.replace('"', '""') + '"'))
            pos = match.end()
        for start, end, value in reversed(edits):
            line = line[:start] + value + line[end:]
        lines[index] = line
    return "".join(lines).encode()


def sparse_patch(before, after):
    # Region layout keeps existing offsets. Record only touched sectors and appended bytes.
    if len(after) < len(before):
        return patch(before, after)
    pieces = []
    for pos in range(0, len(before), 4096):
        a = before[pos : pos + 4096]
        b = after[pos : pos + len(a)]
        if a != b:
            pieces.append({"start": pos, "old": a, "new": b})
    if len(after) > len(before):
        pieces.append({"start": len(before), "old": b"", "new": after[len(before) :]})
    return {"before": sha(before), "after": sha(after), "pieces": pieces}


def transform(p, kind, raw, ident):
    loc = str(p)
    table = "players/" + loc if p.name in PLAYER_FILES else loc
    lower = loc.lower()
    if (
        p.name == "console_history" and p.parent.name == ".paper"
        or p.name == ".console_history"
        or lower.endswith("/vulcan/violations.txt")
    ):
        if contains_identity(raw, ident):
            ident.note("preserved", loc, "Historical commands or violations")
        return raw, []
    if lower.endswith("/dynmap/ids-by-ip.txt"):
        obj = parse_yaml(raw.decode("utf8"))
        if obj is None and not raw.strip():
            return raw, []
        if not isinstance(obj, dict) or not all(
            isinstance(names, list) and all(isinstance(name, str) for name in names)
            for names in obj.values()
        ):
            raise ValueError("Unsupported dynmap IP cache format")
        result = {}
        for address, names in obj.items():
            values = [ident.scalar(name, "name", loc + ".players[]") for name in names]
            if ident.merge and values != names:
                seen = False
                deduped = []
                for value in values:
                    if value.casefold() == ident.new.casefold():
                        if seen:
                            continue
                        seen = True
                    deduped.append(value)
                values = deduped
            result[address] = values
        return (render_yaml(result) if result != obj else raw), []
    if kind == "region":
        return nbt.region(raw, p, ident)
    if kind == "nbt":
        return nbt.convert_file(raw, ident, loc), []
    if kind == "external-chunk":
        data = nbt.lz4(raw) if raw.startswith(b"LZ4Block") else raw
        changed = nbt.convert_file(data, ident, loc)
        if changed == data:
            return raw, []
        return (nbt.lz4(changed, True) if raw.startswith(b"LZ4Block") else changed), []
    if kind == "csv":
        if "/shopkeepers/trade-logs/" in lower:
            if not (contains_identity(raw, ident) or contains_identity(raw, ident, target=True)):
                return raw, []
            return shopkeepers_log(raw, ident, loc), []
        text = raw.decode("utf8")
        # Shopkeepers trade logs may start with a one-character metadata row
        # before the actual CSV header. Keep that row byte-for-byte while
        # giving the CSV parser the real header and records.
        prefix = ""
        while True:
            line_end = text.find("\n")
            if line_end < 0:
                break
            first = text[: line_end + 1]
            if first.strip() not in ("", ","):
                break
            prefix += first
            text = text[line_end + 1 :]
        dialect = csv.Sniffer().sniff(text[:8192])
        reader = csv.DictReader(io.StringIO(text), dialect=dialect)
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(
            reader.fieldnames
        ):
            raise ValueError("Invalid CSV headers")
        rows = list(reader)
        changed = []
        for row in rows:
            if None in row or any(v is None for v in row.values()):
                raise ValueError("CSV column count mismatch")
            changed.append(
                {
                    key: ident.cell(value, table, key, loc + "." + key)
                    for key, value in row.items()
                }
            )
        if rows == changed:
            return raw, []
        out = io.StringIO()
        writer = csv.DictWriter(out, reader.fieldnames, dialect=dialect)
        writer.writeheader()
        writer.writerows(changed)
        return (prefix + out.getvalue()).encode(), []
    if kind == "toml":
        import tomlkit

        text = raw.decode("utf8")
        parsed = tomllib.loads(text)
        changed = ident.structured(parsed, table, loc)
        if parsed == changed:
            return raw, []
        document = tomlkit.parse(text)

        def update(node, before, after):
            for key, value in before.items():
                new_key = (
                    ident.new_uuid
                    if key == ident.old_uuid
                    else ident.new if key == ident.old else key
                )
                if new_key not in after:
                    new_key = ident.new.lower() if key == ident.old.lower() else key
                if new_key != key:
                    node[new_key] = node.pop(key)
                if isinstance(value, dict) and isinstance(after[new_key], dict):
                    update(node[new_key], value, after[new_key])
                elif value != after[new_key]:
                    node[new_key] = after[new_key]

        update(document, parsed, changed)
        out = tomlkit.dumps(document)
        if tomllib.loads(out) != changed:
            raise ValueError("TOML roundtrip mismatch")
        return out.encode(), []
    if kind == "properties":
        text = raw.decode("utf8")
        out = []
        for line in text.splitlines(keepends=True):
            match = re.match(
                r"^(\s*)([^#!\s:=][^:=]*?)(\s*[:=]\s*)(.*?)(\r?\n)?$", line
            )
            if not match:
                if ident.old_uuid in line or ident.old in line:
                    ident.note("unknown", loc, "Escaped/multiline properties entry")
                out.append(line)
                continue
            prefix, key, separator, value, ending = match.groups()
            new_value = ident.cell(value, table, key, loc + "." + key)
            key_role = (
                "uuid"
                if ident.raw_uuid(key)
                else (
                    "name"
                    if key.lower() in (ident.old.lower(), ident.new.lower())
                    else "preserve"
                )
            )
            new_key = ident.scalar(key, key_role, loc + "#key")
            out.append(prefix + new_key + separator + new_value + (ending or ""))
        return "".join(out).encode(), []
    if kind in ("yaml", "json"):
        text = raw.decode("utf8")
        obj = parse_yaml(text) if kind == "yaml" else parse_json(text)
        if ident.merge and lower.endswith("/deluxetags/userdata/player_tags.yml") and isinstance(obj, dict):
            source = [k for k in obj if ident.raw_uuid(k) == ident.raw_old]
            target = [k for k in obj if ident.raw_uuid(k) == ident.raw_new]
            if source and target:
                if len(source) != 1 or len(target) != 1 or not all(isinstance(obj[k], str) for k in source + target):
                    raise ValueError("Ambiguous DeluxeTags selected tag")
                merged = dict(obj)
                merged[target[0]] = merged.pop(source[0])
                ident.note("changes", loc + "#selected-tag", source[0])
                return render_yaml(merged), []
        if ident.merge and p.name == "usercache.json" and isinstance(obj, list):
            selected = {uid: [] for uid in (ident.raw_old, ident.raw_new)}
            for index, row in enumerate(obj):
                if not isinstance(row, dict):
                    continue
                uid = ident.raw_uuid(row.get("uuid"))
                name = row.get("name")
                if isinstance(name, str) and (
                    name.casefold() == ident.old.casefold() and uid != ident.raw_old
                    or name.casefold() == ident.new.casefold() and uid != ident.raw_new
                ):
                    raise ValueError("Player cache name bound to another UUID")
                if uid in selected:
                    selected[uid].append(index)
            old_rows, new_rows = selected[ident.raw_old], selected[ident.raw_new]
            if old_rows and new_rows:
                if len(old_rows) != 1 or len(new_rows) != 1:
                    raise ValueError("Ambiguous player cache rows")
                idx = old_rows[0]
                merged = ident.merge_maps(obj[idx], obj[new_rows[0]])
                obj = [merged if i == idx else v for i, v in enumerate(obj) if i != new_rows[0]]
        changed = ident.structured(obj, table, loc)
        if changed == obj:
            return raw, []
        if kind == "yaml":
            if "/realisticseasons/" in lower or "/cargowhitelist/" in lower:
                def shape(v):
                    if isinstance(v, dict):
                        return (len(v), tuple(shape(x) for x in v.values()))
                    if isinstance(v, list):
                        return (len(v), tuple(shape(x) for x in v))
                    return None
                if shape(obj) != shape(changed):
                    return render_yaml(changed), []
            edits = []
            seen = set()

            def visit(node, before, after):
                if before == after:
                    return
                if id(node) in seen:
                    raise ValueError("Changed YAML alias needs an explicit adapter")
                seen.add(id(node))
                if isinstance(node, yaml.MappingNode):
                    if len(node.value) != len(before) or len(before) != len(after):
                        raise ValueError(
                            "Duplicate YAML keys or unsupported mapping change"
                        )
                    for (
                        (key_node, value_node),
                        (old_key, old_value),
                        (new_key, new_value),
                    ) in zip(node.value, before.items(), after.items()):
                        visit(key_node, old_key, new_key)
                        visit(value_node, old_value, new_value)
                elif isinstance(node, yaml.SequenceNode):
                    for child, old_value, new_value in zip(node.value, before, after):
                        visit(child, old_value, new_value)
                elif isinstance(before, str) and isinstance(after, str):
                    edits.append(
                        (
                            node.start_mark.index,
                            node.end_mark.index,
                            json.dumps(after, ensure_ascii=False),
                        )
                    )
                else:
                    raise ValueError("Unsupported YAML scalar change")

            visit(yaml.compose(text), obj, changed)
            out = text
            for start, end, value in sorted(edits, reverse=True):
                out = out[:start] + value + out[end:]
        else:
            out = json.dumps(changed, ensure_ascii=False, indent=2) + "\n"
        # Parser roundtrip must preserve the planned structure exactly.
        if (parse_yaml(out) if kind == "yaml" else parse_json(out)) != changed:
            raise ValueError("Structured file roundtrip failed " + loc)
        return out.encode(), []
    if p.name == "premium_names.cache":
        lines = raw.decode("utf8").splitlines()
        out = []
        for line in lines:
            if line.lower() == ident.new.lower():
                ident.note("collisions", loc, line)
            if line.lower() == ident.old.lower():
                ident.note("changes", loc, line)
                if ident.premium:
                    out.append(ident.new.lower())
            else:
                out.append(line)
        if ident.premium and ident.new.lower() not in [v.lower() for v in out]:
            out.append(ident.new.lower())
            ident.note("changes", loc, "Enable verified premium name cache")
        return ("\n".join(out) + "\n").encode() if out != lines else raw, []
    if kind in ("properties", "text-cache", "csv", "text", "toml", "config"):
        text = raw.decode("utf8")
        # Cache files containing a single exact identity per line are discoverable.
        if kind == "text-cache":
            lines = text.splitlines(keepends=True)
            out = []
            for line in lines:
                value = line.rstrip("\r\n")
                new = ident.scalar(
                    value, "uuid" if ident.raw_uuid(value) else "name", loc
                )
                out.append(new + line[len(value) :])
            return "".join(out).encode(), []
        if (
            ident.old_uuid in text.lower()
            or ident.old_uuid.replace("-", "") in text.lower()
            or re.search(
                r"(?<![A-Za-z0-9_])" + re.escape(ident.old) + r"(?![A-Za-z0-9_])",
                text,
                re.I,
            )
        ):
            ident.note(
                "unknown",
                loc,
                "Text format requires structured field adapter / explicit rule",
            )
        if (
            ident.new_uuid in text.lower()
            or ident.new_uuid.replace("-", "") in text.lower()
            or (
                ident.old.lower() != ident.new.lower()
                and re.search(
                    r"(?<![A-Za-z0-9_])" + re.escape(ident.new) + r"(?![A-Za-z0-9_])",
                    text,
                    re.I,
                )
            )
        ):
            ident.note("collisions", loc, "Text format contains target identity")
        return raw, []
    # Unsupported binary formats cannot silently hide an account reference.
    old_name = re.search(
        rb"(?<![A-Za-z0-9_])" + ident.old.encode() + rb"(?![A-Za-z0-9_])", raw, re.I
    )
    lowered = raw.lower()
    if (
        ident.raw_old in raw
        or ident.old_uuid.encode() in lowered
        or ident.old_uuid.replace("-", "").encode() in lowered
        or old_name
    ):
        ident.note("unknown", loc, "Opaque format contains source identity")
    if (
        ident.raw_new in raw
        or ident.new_uuid.encode() in lowered
        or ident.new_uuid.replace("-", "").encode() in lowered
        or (
            ident.old.lower() != ident.new.lower()
            and re.search(
                rb"(?<![A-Za-z0-9_])" + ident.new.encode() + rb"(?![A-Za-z0-9_])",
                raw,
                re.I,
            )
        )
    ):
        ident.note("collisions", loc, "Opaque format contains target identity")
    return raw, []


def merge_file_type(path):
    parts = [s.lower() for s in path.parts]
    if path.parent.name in ("playerdata", "data") and (
        "playerdata" in parts or "players" in parts
    ) and path.suffix in (".dat", ".dat_old"):
        return "playerdata"
    if path.suffix == ".json" and path.parent.name in ("stats", "advancements"):
        return "json"
    if path.suffix == ".json" and parts[-4:-1] == ["plugins", "imageframe", "players"]:
        return "json"
    return None


def moves(cfg, ident, job_id=None):
    root = Path(cfg["networkRoot"])
    result = []
    collisions = []
    skip = set(cfg.get("exclude", [])) | {
        "HammerMigrate",
        "libraries",
        "bundler",
        ".git",
        ".paper-remapped",
        "logs",
        "node_modules",
    }
    for server in cfg["servers"]:
        for directory, dirs, files in os.walk(root / server, followlinks=False):
            parent = Path(directory)
            for name in list(dirs):
                if (
                    (parent / name).is_symlink()
                    or plan_response_cache((parent / name).relative_to(root / server))
                    or name in skip
                    or name == "cache"
                    and parent == root / server
                    or HISTORY.search(name)
                    or ignored_path(cfg, str((parent / name).relative_to(root)))
                ):
                    if (
                        name in ("backups", "backup")
                        and "InventoryRollbackPlus" in parent.parts
                    ):
                        continue
                    dirs.remove(name)
            for name in dirs + files:
                p = parent / name
                if p.is_symlink() or ignored_path(cfg, str(p.relative_to(root))):
                    continue
                changed = name
                token = name.split(".", 1)[0]
                raw_uuid = ident.raw_uuid(token)
                source_name = token.lower() == ident.old.lower()
                target_name = token.lower() == ident.new.lower() and not source_name
                role = "unknown"
                player_directories = {
                    "players",
                    "playerdata",
                    "userdata",
                    "users",
                    "user",
                    "stats",
                    "advancements",
                    "profiles",
                    "preferences",
                    "backups",
                    "backup",
                    "history",
                    "cache",
                }
                if any(
                    part.lower() in player_directories
                    for part in p.parent.relative_to(root / server).parts
                ):
                    role = "name"
                if p.is_dir() and (p / "level.dat").exists():
                    role = "preserve"
                if (
                    p.parent == root / server
                    or p.name.lower()
                    in {
                        "config.yml",
                        "config.yaml",
                        "config.json",
                        "settings.yml",
                        "data.yml",
                        "storage.yml",
                        "messages.yml",
                        "database.yml",
                    }
                    and role == "unknown"
                ):
                    role = "preserve"
                for rule in ident.rules:
                    if re.fullmatch(rule["location"], str(p) + "#path"):
                        role = rule["role"]
                        break
                if source_name and role == "name":
                    changed = ident.new + name[len(token) :]
                elif source_name and role == "unknown":
                    ident.note(
                        "unknown",
                        str(p) + "#path",
                        "Source-named path needs a player-storage context or field rule",
                    )
                if target_name and role == "name":
                    collisions.append((p, "Existing target username path"))
                if raw_uuid == ident.raw_old:
                    changed = (
                        ident.new_uuid
                        if "-" in token
                        else ident.new_uuid.replace("-", "")
                    ) + name[len(token) :]
                if raw_uuid == ident.raw_new:
                    collisions.append((p, "Existing target UUID path"))
                if changed != name:
                    target = p.with_name(changed)
                    action = {
                        "kind": "move",
                        "source": str(p.relative_to(root)),
                        "target": str(target.relative_to(root)),
                        "directory": p.is_dir(),
                    }
                    if any(
                        n != name and n.lower() == changed.lower()
                        for n in os.listdir(parent)
                    ):
                        semantic = merge_file_type(p)
                        if (
                            ident.merge and semantic and p.is_file()
                            and target.is_file() and not target.is_symlink()
                            and job_id and re.fullmatch(r"[A-Za-z0-9_-]+", job_id)
                        ):
                            retired = root / server / "plugins/HammerMigrate/retired" / job_id / target.relative_to(root / server)
                            if not retired.exists():
                                action["displace"] = str(retired.relative_to(root))
                                action["mergeFileType"] = semantic
                            else:
                                ident.note("collisions", str(p), "Target archive already exists")
                        else:
                            ident.note("collisions", str(p), "Destination already exists")
                    result.append(action)
    displaced = {root / a["target"] for a in result if "displace" in a}
    for p, reason in collisions:
        if p not in displaced and not (ident.merge and merge_file_type(p) and p.is_file()):
            ident.note("collisions", str(p), reason)
    actions = []
    for action in sorted(result, key=lambda x: (-len(Path(x["source"]).parts), x["source"])):
        if "displace" in action:
            actions.append({"kind": "move", "source": action["target"], "target": action["displace"], "directory": False})
        actions.append(action)
    return actions
