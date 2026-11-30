"""Resolve the required fields and supported type constraints of a case contract."""
from __future__ import annotations

TYPES = {
    "string": (str,),
    "number": (int, float),
    "integer": (int,),
    "boolean": (bool,),
    "object": (dict,),
    "array": (list,),
    "null": (type(None),),
}

SCHEMA_META_KEYS = {
    "type", "properties", "required", "required_fields", "fields",
    "additionalProperties", "$schema", "title", "description",
    "items", "enum", "minProperties",
}


def contract_fields(contract):
    """Return {required_field_name: rule_dict} from list, JSON-schema dict, or plain field map."""
    if not contract:
        return {}
    if isinstance(contract, list):
        return {name: {} for name in contract if isinstance(name, str)}
    if isinstance(contract, dict):
        is_schema = (
            "properties" in contract
            or isinstance(contract.get("required"), list)
            or isinstance(contract.get("required_fields"), list)
            or "fields" in contract
            or (bool(contract) and set(contract.keys()) <= SCHEMA_META_KEYS)
        )
        if is_schema:
            props = contract.get("properties") if isinstance(contract.get("properties"), dict) else {}
            req = None
            if isinstance(contract.get("required"), list):
                req = contract["required"]
            elif isinstance(contract.get("required_fields"), list):
                req = contract["required_fields"]
            if req is not None:
                return {name: props.get(name, {}) for name in req if isinstance(name, str)}
            if isinstance(contract.get("fields"), list):
                return {name: props.get(name, {}) for name in contract["fields"] if isinstance(name, str)}
            if isinstance(contract.get("fields"), dict):
                return dict(contract["fields"])
            if props:
                return dict(props)
            return {}
        return dict(contract)
    return {}


def contract_optional_properties(contract) -> dict:
    """Return optional/declared property schemas when contract uses a schema object."""
    if isinstance(contract, dict) and isinstance(contract.get("properties"), dict):
        return dict(contract["properties"])
    return {}


def field_errors(value, rule, path, *, required=True):
    """Check common JSON Schema field constraints and simple name-to-type maps."""
    if isinstance(rule, str):
        rule = {"type": rule} if rule in TYPES else {}
    if not isinstance(rule, dict):
        rule = {}
    kind = rule.get("type", [])
    kinds = [kind] if isinstance(kind, str) else kind
    allowed = tuple(t for k in kinds for t in TYPES.get(k, ()))
    nullable = rule.get("nullable") is True or "null" in kinds or None in rule.get("enum", [])
    if required and value is None and not nullable:
        yield f"{path} is null"
        return
    if value is None and nullable:
        return
    if allowed and type(value) not in allowed:
        yield f"{path} must have type {kind}"
        return
    if "enum" in rule and value not in rule["enum"]:
        yield f"{path} must be one of {rule['enum']}"
    if isinstance(value, str):
        if (required and not value.strip() and rule.get("minLength") != 0) or len(value) < rule.get("minLength", 0):
            yield f"{path} is blank or shorter than required"
    elif isinstance(value, list):
        if len(value) < rule.get("minItems", 0):
            yield f"{path} has too few items"
        if isinstance(rule.get("items"), dict):
            for i, item in enumerate(value):
                yield from field_errors(item, rule["items"], f"{path}[{i}]", required=False)
    elif isinstance(value, dict):
        if len(value) < rule.get("minProperties", 0):
            yield f"{path} has too few properties"
        for name in rule.get("required", []):
            if name not in value:
                yield f"{path}.{name} is missing"
        for name, child in rule.get("properties", {}).items():
            if name in value:
                yield from field_errors(value[name], child, f"{path}.{name}", required=name in rule.get("required", []))
