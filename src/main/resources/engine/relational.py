"""Account merges whose plugin semantics differ from generic row updates.

Only explicit --merge requests can retire singleton rows. Particle groups retain
both stable UUIDs and all child references, even when their saved names collide.
"""

import json


def operation(meta, before, after, method):
    if not meta["pk"] or any(before[k] is None for k in meta["pk"]):
        raise ValueError("Merge requires a unique row locator on " + meta["name"])
    if meta.get("engine") not in (None, "InnoDB"):
        raise ValueError("Merge requires a transactional table on " + meta["name"])
    if any("generated" in c.get("extra", "").lower() for c in meta["columns"]):
        raise ValueError("Merge requires an explicit generated column adapter on " + meta["name"])
    return dict(table=meta["name"], pk=meta["pk"], before=before, after=after, method=method)


SINGLETONS = {
    "playerpoints_points": "uuid",
    "playerpoints_username_cache": "uuid",
    "playerparticles_settings": "player_uuid",
    "authme": "uuid",
    "plan_users": "uuid",
    "plan_version_protocol": "uuid",
    "plan_platforms": "uuid",
    "plan_allowlist_bounce": "uuid",
    "qs_players": "uuid",
    "xconomy": "uid",
    "xconomylogin": "uuid",
    "xconomyuuid": "uuid",
    "pk_players": "uuid",
    "pk_board": "uuid",
    "huskhomes_users": "uuid",
    "luckperms_players": "uuid",
    "playerdata": "uuid",
    "uuid_cache": "uuid",
    "user_perferences": "uuid",
}

PLAN_DATA = {
    "plan_user_info": ("server_id",),
    "plan_geolocations": ("last_used",),
    "plan_sessions": (),
    "plan_world_times": (),
    "plan_ping": (),
}
KEYED_REFERENCES = {
    "plan_extension_groups": ("provider_id", "group_name"),
    "plan_extension_user_values": ("provider_id",),
    "plan_extension_user_table_values": ("table_id", "table_row"),
    "plan_nicknames": ("server_uuid", "nickname"),
    "pk_cooldowns": ("cooldown",),
    "pk_presets": ("name",),
    "pk_stats": ("statId",),
    "luckperms_user_permissions": ("permission", "server", "world", "contexts"),
}


def merge_operations(db, identity, meta, operations, rows, location):
    table = meta["name"]
    semantic = meta.get("semanticTable", table).lower()
    endpoint = db.endpoint.get("path", "").lower()
    if semantic == "uuid_cache" and "/worldguard/" not in endpoint:
        return operations
    if semantic == "user_perferences" and "/interactionvisualizer/" not in endpoint:
        return operations
    if semantic == "playerdata" and not (
        db.endpoint.get("database", "").lower().endswith("litesignin")
        or str(db.endpoint.get("plugin", "")).lower() == "litesignin"
    ):
        return operations
    columns = {c["name"].lower(): c["name"] for c in meta["columns"]}
    column = columns.get(
        "owner_uuid" if semantic == "playerparticles_group" else
        "uuid" if semantic in KEYED_REFERENCES else SINGLETONS.get(semantic)
    )
    if not identity.merge or not column:
        return operations
    if semantic in SINGLETONS:
        for row in rows:
            names = [
                v for k, v in row.items()
                if k.lower() in ("username", "realname", "name", "player", "cachedname", "javausername")
                and identity.role(semantic, k, location + "." + k) in ("name", "identity")
            ]
            if any(
                isinstance(v, str) and v.lower() == identity.new.lower() for v in names
            ):
                if identity.raw_uuid(row.get(column)) not in (
                    identity.raw_old,
                    identity.raw_new,
                ):
                    raise ValueError("Target name refers to another UUID: " + location)
    source = [r for r in rows if identity.raw_uuid(r.get(column)) == identity.raw_old]
    target = [r for r in rows if identity.raw_uuid(r.get(column)) == identity.raw_new]
    if semantic in KEYED_REFERENCES:
        key_fields = [columns.get(k.lower()) for k in KEYED_REFERENCES[semantic]]
        # A different storage version needs its own identity key.
        if not all(key_fields):
            if source and target:
                raise ValueError("Cannot identify duplicate plugin rows on " + location)
            return operations
        def key(row):
            parts = []
            for k in key_fields:
                value = row[k]
                if semantic == "luckperms_user_permissions":
                    if k.lower() == "contexts":
                        value = json.dumps(json.loads(value), sort_keys=True)
                    elif isinstance(value, str):
                        value = value.casefold()
                    # Temporary and permanent nodes remain independent.
                parts.append(value)
            if semantic == "luckperms_user_permissions":
                parts += [bool(row.get("expiry"))]
            return tuple(parts)
        old_keys = {key(r) for r in source}
        for row in target:
            if key(row) in old_keys:
                operations[:] = [op for op in operations if op["before"] != row]
                operations.append(operation(meta, row, None, "retire-merged-reference"))
        return operations
    if semantic == "playerparticles_group":
        occupied = {r["name"].casefold() for r in source + target}
        for old in source:
            for current in target:
                if old["name"].casefold() != current["name"].casefold():
                    continue
                base = "recovery-target-" + current["name"]
                name, number = base, 1
                while name.casefold() in occupied:
                    name = base + "-" + str(number)
                    number += 1
                if len(name) > 100:
                    raise ValueError("Particle group recovery name is too long")
                occupied.add(name.casefold())
                operations.append(
                    dict(
                        table=table,
                        pk=meta["pk"],
                        before=current,
                        after=dict(current, name=name),
                        method="preserve-target-group",
                    )
                )
    else:
        if len(source) > 1 or len(target) > 1:
            raise ValueError("Ambiguous singleton plugin account: " + location)
        if source and target:
            source_op = next((o for o in operations if o["before"] == source[0]), None)
            if source_op is None:
                raise ValueError("Missing source account operation on " + location)
            if semantic == "playerpoints_points":
                total = source[0]["points"] + target[0]["points"]
                if not -(2**31) <= total < 2**31:
                    raise ValueError(
                        "PlayerPoints merged balance exceeds signed integer range"
                    )
                source_op["after"]["points"] = total
                source_op["method"] = "sum-playerpoints-balances"
            if semantic == "plan_users":
                if "registered" in source[0]:
                    times = [v for v in (source[0]["registered"], target[0]["registered"]) if v is not None]
                    if times:
                        source_op["after"]["registered"] = min(times)
                if "times_kicked" in source[0]:
                    source_op["after"]["times_kicked"] = (source[0]["times_kicked"] or 0) + (target[0]["times_kicked"] or 0)
            operations[:] = [op for op in operations if op["before"] != target[0]]
            operations.insert(0, operation(meta, target[0], None, "retire-merged-account"))
    # Every destination identity in a supported singleton/group table has now
    # been explicitly retained or handled. Unrecognized columns still block.
    identity.collisions[:] = [
        c
        for c in identity.collisions
        if not (
            c["location"] == location + "." + column
            or semantic in ("authme", "playerpoints_username_cache")
            and c["location"].rsplit(".", 1)[0] == location
            and c["location"].rsplit(".", 1)[1].lower() in ("username", "realname")
        )
    ]
    return operations


def repoint_plan_users(db, tables, ops):
    """Retain the source Plan ID and redirect target sessions and other child rows."""
    dropped = next((o for o in ops if o["table"] == "plan_users" and o["after"] is None), None)
    if dropped is None:
        return
    source = next(o for o in ops if o["table"] == "plan_users" and o["after"] is not None)
    old_id, target_id = source["before"]["id"], dropped["before"]["id"]
    table_map = {item["name"]: item for item in tables}
    schema = db.endpoint.get("database")
    for fk in db.foreign_keys():
        if fk["REFERENCED_TABLE_SCHEMA"] == schema and fk["REFERENCED_TABLE_NAME"] == "plan_users":
            if (fk["TABLE_SCHEMA"] != schema or fk["TABLE_NAME"] not in PLAN_DATA
                    or fk["COLUMN_NAME"] != "user_id" or fk["REFERENCED_COLUMN_NAME"] != "id"):
                raise ValueError("Unsupported Plan user foreign key: " + fk["TABLE_NAME"])
    for table, keys in PLAN_DATA.items():
        if table not in table_map:
            continue
        meta = table_map[table]
        column_names = {c["name"] for c in meta["columns"]}
        if not {"user_id", *keys} <= column_names:
            raise ValueError("Unsupported Plan child schema on " + table)
        rows = db.execute(
            "SELECT * FROM " + db.q(table) + " WHERE " + db.q("user_id")
            + " IN (" + ",".join([db.mark()] * 2) + ")",
            [old_id, target_id],
        )["rows"]
        def key(row):
            return tuple(row[k] for k in keys)
        occupied = {key(row) for row in rows if row["user_id"] == old_id}
        for row in rows:
            if row["user_id"] != target_id:
                continue
            previous = next((o for o in ops if o["table"] == table and o["before"] == row), None)
            if previous:
                ops.remove(previous)
            if keys and key(row) in occupied:
                ops.append(operation(meta, row, None, "retire-duplicate-plan-child"))
            else:
                changed = dict(previous["after"] if previous else row, user_id=old_id)
                ops.append(operation(meta, row, changed, "repoint-plan-child"))
                if keys:
                    occupied.add(key(row))
